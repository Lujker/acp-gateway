"""Two individual enrollments, loopback-only exchanged packets. No dispatcher or model."""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import offline
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.connectors.mesh_lan_keys import install
from acp_gateway.connectors.offline_grant import Grant
from fakes.mesh import local_island
from fakes.offline import SAMPLE, TOKEN, enrolled, report

NETWORK = "192.168.10.0/24"


@asynccontextmanager
async def task_port():
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    yield port


@pytest.fixture(scope="module")
def pcs(tmp_path_factory):
    from time import monotonic, time

    # These profiles share a journal across link tests. Keep host wall-clock
    # corrections out of that journal. Clock changes are injected separately.
    epoch, start = time(), monotonic()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(offline, "now", lambda: int(epoch + (monotonic() - start)))
        yield _paired_profiles(tmp_path_factory)


def _paired_profiles(tmp_path_factory):
    from acp_gateway.connectors.offline_contact import Contact, interfaces

    root = tmp_path_factory.mktemp("owner-links")
    configs = {}
    stores = {}
    pins = {}
    for name in ("home", "mini"):
        folder = root / name
        folder.mkdir(mode=0o700)
        cfg = configs[name] = enrolled(folder, computer=name)
        if name == "mini":
            (folder / "computer.key").write_text("acpc_" + "A" * 43, encoding="ascii")
        identity = stores[name] = MeshIdentity(cfg.settings.resolved_data_dir())
        pins[name] = identity.initialize(name).fingerprint
    for name, other in (("home", "mini"), ("mini", "home")):
        stores[name].trust(other, stores[other].public_path, pins[other])
    install(stores["home"], "mini", source=install(stores["mini"], "home"))
    return SimpleNamespace(
        source=Contact.open(configs["home"], "mini", server=False),
        target=Contact.open(configs["mini"], "home", server=True),
        home=configs["home"],
        mini=configs["mini"],
        pin=pins["home"],
        root=root,
        local=interfaces([("mini", NETWORK)]),
        remote=interfaces([("home", NETWORK)]),
    )


@pytest.fixture
def island(monkeypatch):
    return local_island(monkeypatch)


@pytest.fixture
def job(pcs):
    offline.execute(pcs.mini, "enable")
    report(pcs.root / "mini")
    return offline.execute(pcs.mini, "prepare")["task_id"]


def offer(pcs, job, **kw):
    return Grant.issue(pcs.mini, pcs.target, job, fingerprint=pcs.pin, **kw)


async def remote(pcs, port, cmd, job):
    from acp_gateway.connectors.offline_share import exchange

    return await exchange(pcs.source, pcs.remote, port, cmd, job)


async def test_live_link_scope_read_only_then_one_cancelled_job(pcs, island, job):
    from acp_gateway.connectors.offline_share import share

    assert not island.servers and not island.sent
    other = offline.execute(pcs.mini, "prepare")["task_id"]
    async with task_port() as port:
        first = offer(pcs, job)
        async with share(first, pcs.local, port):
            assert not island.sent
            assert (await remote(pcs, port, "show", job))["state"] == "prepared"
            for cmd, target in [("run", job), ("cancel", job), ("show", other)]:
                with pytest.raises(ValueError, match="verified"):
                    await remote(pcs, port, cmd, target)
        assert not first.live()
        assert all(sock.fileno() < 0 for sock in island.servers)
        assert offline.execute(pcs.mini, "show", task_id=job)["state"] == "prepared"
        second = offer(pcs, job, allow_cancel=True, allow_run=True)
        async with share(second, pcs.local, port):
            result = await remote(pcs, port, "cancel", job)
            assert result["state"] == "cancelled"
            assert await remote(pcs, port, "run", job) == result
        assert offline.execute(pcs.mini, "show", task_id=other)["state"] == "prepared"


async def test_response_lost_after_execution_and_both_lan_ips_change(pcs, job, island, monkeypatch):
    from acp_gateway.connectors import offline_wire
    from acp_gateway.connectors.offline_share import share

    calls = []
    read = offline.read_report

    def count(path):
        calls.append(True)
        return read(path)

    monkeypatch.setattr(offline, "read_report", count)
    send = offline_wire.response

    def disconnect(packet, result):
        assert result["state"] == "succeeded"
        raise ConnectionResetError

    monkeypatch.setattr(offline_wire, "response", disconnect)
    async with task_port() as port, share(offer(pcs, job, allow_run=True), pcs.local, port):
        with pytest.raises(ValueError, match="verified"):
            await remote(pcs, port, "run", job)
        assert len(calls) == 1 and island.sent == [port]
        monkeypatch.setattr(offline_wire, "response", send)
        old = island.servers[0]
        island.responder = "127.0.0.3"
        island.client = "127.0.0.4"
        async with asyncio.timeout(4):
            while old.fileno() >= 0 or len(island.servers) < 2:
                await asyncio.sleep(0.02)
        result = await remote(pcs, port, "show", job)
        assert result["computer"] == "mini" and result["result"] == SAMPLE
        assert await remote(pcs, port, "run", job) == result
        assert len(calls) == 1
    assert offline.execute(pcs.mini, "run", task_id=job) == result
    assert len(calls) == 1


async def test_old_challenge_unconfirmed_op_and_no_discovery_admission(pcs, job, island):
    from acp_gateway.connectors import offline_wire
    from acp_gateway.connectors.offline_share import dial, share

    async with task_port() as port, share(offer(pcs, job, allow_run=True), pcs.local, port):
        async with dial(pcs.source, pcs.remote, port) as (r, _):
            old = await r.readexactly(16)
        async with dial(pcs.source, pcs.remote, port) as (r, w):
            assert await r.readexactly(16) != old
            w.write(offline_wire.request(old, "run", job))
            await w.drain()
            assert await asyncio.wait_for(r.read(), 2) == b""
        # An unconfirmed connection is closed before either side sends
        # a TLS certificate. It can fail on connect or on the first read.
        with pytest.raises((OSError, asyncio.IncompleteReadError)):
            reader, writer = await asyncio.open_connection(
                island.responder,
                port,
                local_addr=(island.client, 0),
                ssl=pcs.source.context,
                server_hostname=island.responder,
            )
            try:
                await asyncio.wait_for(reader.readexactly(16), 2)
            finally:
                writer.close()
                await writer.wait_closed()
        assert (await remote(pcs, port, "show", job))["state"] == "prepared"


async def test_disabled_then_reenabled_while_peer_has_an_open_tls_stream(pcs, job, island):
    from acp_gateway.connectors import offline_wire
    from acp_gateway.connectors.offline_share import dial, share

    grant = offer(pcs, job, allow_run=True)
    async with task_port() as port, share(grant, pcs.local, port):
        async with dial(pcs.source, pcs.remote, port) as (r, w):
            nonce = await r.readexactly(16)
            await asyncio.to_thread(offline.execute, pcs.mini, "disable")
            await asyncio.to_thread(offline.execute, pcs.mini, "enable")
            w.write(offline_wire.request(nonce, "run", job))
            await w.drain()
            assert await asyncio.wait_for(r.read(), 5) == b""
        assert not grant.live()
    assert offline.execute(pcs.mini, "show", task_id=job)["state"] == "cancelled"


async def test_cli_no_dispatcher_no_agent_no_automatic_fallback(pcs, island, job, capsys):
    from acp_gateway.connectors.offline_share import share

    async with task_port() as port:
        prefix = ["--config", str(pcs.home.config_path), "offline", "remote", "mini"]
        opts = [job, "--link", "home", NETWORK, "--port", str(port), "--json"]
        async with share(offer(pcs, job, allow_run=True), pcs.local, port):
            assert await asyncio.to_thread(main, [*prefix, "run", *opts]) == 0
            out, err = capsys.readouterr()
            assert not err
            answer = json.loads(out)
            assert answer["task_id"] == job and answer["result"] == SAMPLE
            assert all(text not in out for text in [str(pcs.root), TOKEN, "desk.example", "home"])
            island.drops = True
            assert await asyncio.to_thread(main, [*prefix, "show", *opts]) == 1
            out, err = capsys.readouterr()
            assert not out and "verified" in err and "show" in err and "acpc_" not in err
            # Windows may receive an immediate UDP error. Silent loss consumes
            # both attempts. Neither path may try another port or target.
            assert 2 <= len(island.sent) <= 3 and set(island.sent) == {port}


def test_cli_requires_explicit_owner_on_target_before_any_socket(pcs, job, island, capsys):
    prefix = [
        "--config",
        str(pcs.mini.config_path),
        "offline",
        "share",
        job,
        "--with",
        "home",
        "--link",
        "mini",
        NETWORK,
        "--fingerprint",
        "00" * 32,
    ]
    assert main(prefix) == 1
    out, err = capsys.readouterr()
    assert not out and "fingerprint" in err and not island.sent and not island.servers


async def test_invalid_operation_cannot_initiate_discovery(pcs, island, job):
    for cmd in ("exec", "prompt", "shell", "list", "disable", "queue", "prepare"):
        with pytest.raises(ValueError):
            await remote(pcs, 8769, cmd, job)
    with pytest.raises(ValueError):
        await remote(pcs, 8769, "run", "../bad")
    assert not island.sent


async def test_idle_share_exits_on_local_disable_without_a_network_request(pcs, job, island):
    from acp_gateway.connectors.offline_share import share

    grant = offer(pcs, job)
    async with task_port() as port, share(grant, pcs.local, port) as active:
        await asyncio.to_thread(offline.execute, pcs.mini, "disable")
        await asyncio.wait_for(active.wait_closed(), 8)
        assert not grant.live() and not island.sent
    assert all(s.fileno() < 0 for s in island.servers)


async def test_disappearing_link_can_be_found_again_but_cannot_be_implicitly_replaced(
    pcs, job, island
):
    from acp_gateway.connectors.offline_share import share

    island.responder = None
    grant = offer(pcs, job)
    async with task_port() as port:
        with pytest.raises(ValueError, match="unavailable"):
            async with share(grant, pcs.local, port):
                pytest.fail("unselected LAN")
        assert not grant.live() and not island.sent and not island.servers


async def test_share_cli_displays_exact_scope_and_finishes_after_disable(pcs, job, island, capsys):

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    argv = [
        "--config",
        str(pcs.mini.config_path),
        "offline",
        "share",
        job,
        "--with",
        "home",
        "--link",
        "mini",
        NETWORK,
        "--fingerprint",
        pcs.pin,
        "--port",
        str(port),
        "--ttl",
        "18",
    ]
    # The CLI owns its event loop. local_island uses real loopback sockets on it.
    server = asyncio.create_task(asyncio.to_thread(main, argv))
    try:
        async with asyncio.timeout(12):
            while not island.servers and not server.done():
                await asyncio.sleep(0.05)
        assert island.servers and not server.done()
        assert (await remote(pcs, port, "show", job))["state"] == "prepared"
        with pytest.raises(ValueError, match="verified"):
            await remote(pcs, port, "run", job)
    finally:
        await asyncio.to_thread(offline.execute, pcs.mini, "disable")
    assert await asyncio.wait_for(server, 8) == 0
    out, err = capsys.readouterr()
    assert "Allowed: show." in out and "Models and shell unavailable" in out
    assert job in out and "Sharing" in out and "ended" in out
    assert not err and TOKEN not in out
    assert all(sock.fileno() < 0 for sock in island.servers)


async def test_response_enqueue_and_local_revocation_are_serialized(pcs, job, island, monkeypatch):
    from acp_gateway.connectors.offline_share import share

    original = asyncio.StreamWriter.write
    order = []

    def intercept(writer, data):
        if len(data) == 70:
            # At the precise queue boundary a local revoke cannot have committed.
            try:
                offline.execute(pcs.mini, "disable")
            except ValueError as exc:
                assert "busy" in str(exc)
                order.append("protected")
            else:
                order.append("revoked")
            order.append("enqueue")
        return original(writer, data)

    monkeypatch.setattr(asyncio.StreamWriter, "write", intercept)
    offline.execute(pcs.mini, "run", task_id=job)
    grant = offer(pcs, job)
    async with task_port() as port, share(grant, pcs.local, port):
        result = await remote(pcs, port, "show", job)
        assert result["result"] == SAMPLE
        assert order == ["protected", "enqueue"]
        assert not offline.execute(pcs.mini, "disable")["enabled"]


async def test_no_tls_before_discovery_and_only_one_inflight_handshake(
    pcs, job, island, monkeypatch
):
    import ssl

    from acp_gateway.connectors.mesh_lan import Discovery
    from acp_gateway.connectors.offline_share import share

    calls = []
    original = ssl.SSLContext.wrap_bio

    def count(ctx, *args, **kw):
        if ctx is pcs.target.context:
            calls.append(1)
        return original(ctx, *args, **kw)

    monkeypatch.setattr(ssl.SSLContext, "wrap_bio", count)
    raw = []

    async def connect(port):
        sock = socket.socket()
        raw.append(sock)
        sock.setblocking(False)
        sock.bind((island.client, 0))
        await asyncio.get_running_loop().sock_connect(sock, (island.responder, port))

    async with task_port() as port:
        try:
            async with share(offer(pcs, job), pcs.local, port):
                for _ in range(3):
                    await connect(port)
                await asyncio.sleep(0.15)
                assert not calls
                permitted = Discovery(pcs.remote, {"mini": pcs.source.pair}, set())
                raw.append(await permitted.connect("mini", port))
                async with asyncio.timeout(2):
                    while not calls:
                        await asyncio.sleep(0.01)
                raw.append(await permitted.connect("mini", port))
                await asyncio.sleep(0.08)
                assert len(calls) == 1
            for sock in raw:
                try:
                    async with asyncio.timeout(1):
                        assert not await asyncio.get_running_loop().sock_recv(sock, 64)
                except (ConnectionResetError, ConnectionAbortedError):
                    pass
        finally:
            for sock in raw:
                sock.close()


def test_enrollment_and_preconfirmed_local_mesh_name_are_distinct(pcs, tmp_path):
    from acp_gateway.config import load_config
    from acp_gateway.connectors.offline_contact import Contact

    cfg = pcs.home
    settings = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    settings["connector"] = {
        "mesh": {
            "leaf_id": "home",
            "paths": [["home", "mini"]],
            "peers": {"mini": {"host": "192.168.10.2"}},
        }
    }
    config = tmp_path / "local.yaml"
    config.write_text(json.dumps(settings), encoding="utf-8")
    setup = json.loads((cfg.config_path.parent / "setup.json").read_text(encoding="utf-8"))
    setup["connection"]["computer_id"] = "pc01"
    (tmp_path / "setup.json").write_text(json.dumps(setup), encoding="utf-8")
    alias = load_config(config)
    for server in (True, False):
        contact = Contact.open(alias, "mini", server=server)
        assert contact.computer == "pc01"
        assert contact.owner != pcs.source.owner
        assert contact.pin == pcs.source.pin and contact.pair.local == pcs.source.pair.local


async def test_offline_agent_check_survives_lost_reply_and_address_change(
    pcs, island, monkeypatch, capsys, tmp_path
):
    """Live loopback on both legs with one synthetic agent. No server or model."""
    from acp_gateway.connectors import offline_agent, offline_wire
    from acp_gateway.connectors.offline_share import share
    from fakes.certs import fingerprint, make_cert
    from fakes.fake_goose import FakeGooseServer
    from fakes.offline_agent import ALIAS, BACKEND, setup

    original = pcs.mini.config_path.read_bytes()
    cert, key = make_cert(tmp_path)
    saved = offline_wire.response

    def drop(packet, result):
        if result["state"] == "succeeded":
            raise ConnectionResetError
        return saved(packet, result)

    try:
        with FakeGooseServer(BACKEND, certfile=cert, keyfile=key) as server:
            cfg = setup(
                pcs.root / "mini", url=server.url("wss"), pin=fingerprint(cert), base=pcs.mini
            )
            offline.execute(cfg, "enable")
            task = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
            grant = Grant.issue(
                cfg, pcs.target, task, fingerprint=pcs.pin, agent=True, allow_run=True
            )
            async with task_port() as port, share(grant, pcs.local, port):
                assert (await remote(pcs, port, "agent-show", task))["state"] == "prepared"
                with pytest.raises(ValueError, match="verified"):
                    await remote(pcs, port, "run", task)
                monkeypatch.setattr(offline_wire, "response", drop)
                with pytest.raises(ValueError, match="verified"):
                    await remote(pcs, port, "agent-run", task)
                assert server.log == ["initialize"]
                monkeypatch.setattr(offline_wire, "response", saved)
                island.client = "127.0.0.4"
                old = island.servers[0]
                island.responder = "127.0.0.3"
                async with asyncio.timeout(4):
                    while old.fileno() >= 0 or len(island.servers) < 2:
                        await asyncio.sleep(0.02)
                args = [
                    "--config",
                    str(pcs.home.config_path),
                    "offline",
                    "agent",
                    "remote",
                    "mini",
                    "show",
                    task,
                    "--link",
                    "home",
                    NETWORK,
                    "--port",
                    str(port),
                    "--json",
                ]
                capsys.readouterr()
                assert await asyncio.to_thread(main, args) == 0
                out, err = capsys.readouterr()
                result = json.loads(out)
                assert not err and result["state"] == "succeeded"
                assert result["result"] == {"endpoint": "reachable", "model": "unverified"}
                assert "agent" not in result
                assert all(x not in out for x in (BACKEND, "127.0.0.1", ALIAS, fingerprint(cert)))
                assert await remote(pcs, port, "agent-run", task) == result
                assert not server.sessions and server.log == ["initialize"]
    finally:
        pcs.mini.config_path.write_bytes(original)


async def test_agent_share_cli_is_read_only_until_explicitly_granted(pcs, island, capsys):
    from acp_gateway.connectors import offline_agent
    from fakes.offline_agent import ALIAS, setup

    original = pcs.mini.config_path.read_bytes()
    cfg = setup(pcs.root / "mini", base=pcs.mini)
    try:
        offline.execute(cfg, "enable")
        task = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
        async with task_port() as port:
            argv = [
                "--config",
                str(cfg.config_path),
                "--env-file",
                str(cfg.env_file),
                "offline",
                "agent",
                "share",
                task,
                "--with",
                "home",
                "--link",
                "mini",
                NETWORK,
                "--fingerprint",
                pcs.pin,
                "--port",
                str(port),
                "--ttl",
                "30",
            ]
            server = asyncio.create_task(asyncio.to_thread(main, argv))
            try:
                async with asyncio.timeout(14):
                    while not island.servers and not server.done():
                        await asyncio.sleep(0.05)
                assert island.servers and not server.done()
                assert (await remote(pcs, port, "agent-show", task))["state"] == "prepared"
                with pytest.raises(ValueError, match="verified"):
                    await remote(pcs, port, "agent-run", task)
            finally:
                await asyncio.to_thread(offline.execute, cfg, "disable")
            assert await asyncio.wait_for(server, 10) == 0
            out, err = capsys.readouterr()
            assert "Allowed: show." in out and "agent check" in out and not err
            assert "Test report only" not in out
    finally:
        pcs.mini.config_path.write_bytes(original)


async def test_local_confirmation_outlives_one_request_but_not_its_session(
    pcs, job, island, monkeypatch
):
    from acp_gateway.connectors.offline_share import share

    grant = offer(pcs, job, confirm_run=True)
    async with task_port() as port, share(grant, pcs.local, port) as active:
        reply = await remote(pcs, port, "request", job)
        assert reply["state"] == "prepared" and reply["confirmation"] == "requested"
        req = grant.pending
        assert req.task_id == job and req.computer == "mini" and req.peer == "home"
        with pytest.raises(ValueError, match="verified"):
            await remote(pcs, port, "run", job)
        assert (await remote(pcs, port, "show", job))["state"] == "prepared"
        original = offline.read_report
        calls = []

        def count(directory):
            calls.append(1)
            return original(directory)

        monkeypatch.setattr(offline, "read_report", count)
        assert (await active.decide(req, approve=True))["result"] == SAMPLE
        assert (await remote(pcs, port, "show", job))["result"] == SAMPLE
    async with task_port() as port, share(offer(pcs, job), pcs.local, port):
        assert (await remote(pcs, port, "show", job))["result"] == SAMPLE
    assert calls == [1]
    other = offline.execute(pcs.mini, "prepare")["task_id"]
    second = offer(pcs, other, confirm_run=True)
    async with task_port() as port, share(second, pcs.local, port):
        assert (await remote(pcs, port, "request", other))["confirmation"] == "requested"
        waiting = second.pending
    with pytest.raises(ValueError):
        second.decide(waiting, approve=True)
    assert offline.execute(pcs.mini, "show", task_id=other)["state"] == "prepared"


@pytest.mark.parametrize("consent", [False, True])
async def test_two_cli_owners_request_a_report_without_holding_the_channel(
    pcs, job, island, capsys, monkeypatch, consent
):
    import re
    import threading

    from acp_gateway.cli import offline_confirm

    # Only the local keyboard is simulated. Both CLIs and both TLS peers are real.
    answer = threading.Event()
    challenge = []
    displayed = threading.Event()
    original = offline_confirm.print_line

    def observe(text):
        original(text)
        if match := re.search("type ([0-9a-f]{6}) and press", text):
            challenge.append(match.group(1))
            displayed.set()

    def poll(_):
        if answer.is_set():
            return challenge[0] if consent else ""
        return None

    monkeypatch.setattr(offline_confirm, "require_terminal", lambda: None)
    monkeypatch.setattr(offline_confirm, "print_line", observe)
    monkeypatch.setattr(offline_confirm.Terminal, "poll", poll)
    async with task_port() as port:
        argv = [
            "--config",
            str(pcs.mini.config_path),
            "offline",
            "share",
            job,
            "--with",
            "home",
            "--link",
            "mini",
            NETWORK,
            "--fingerprint",
            pcs.pin,
            "--confirm-run",
            "--port",
            str(port),
            "--ttl",
            "60",
        ]
        prefix = ["--config", str(pcs.home.config_path), "offline", "remote", "mini"]
        suffix = [job, "--link", "home", NETWORK, "--port", str(port), "--json"]
        server = asyncio.create_task(asyncio.to_thread(main, argv))
        try:
            async with asyncio.timeout(15):
                while not island.servers and not server.done():
                    await asyncio.sleep(0.05)
            assert island.servers and not server.done()
            assert await asyncio.to_thread(main, [*prefix, "request", *suffix]) == 0
            assert await asyncio.to_thread(displayed.wait, 8)
            header, err = capsys.readouterr()
            rows = [json.loads(line) for line in header.splitlines() if line.startswith("{")]
            assert not err and len(rows) == 1
            ack = rows[0]
            assert ack["confirmation"] == "requested" and ack["task_id"] == job
            assert set(ack) == {
                "action",
                "computer",
                "task_id",
                "state",
                "created_at",
                "updated_at",
                "expires_at",
                "confirmation",
            }
            # The first exchange is already over. Even a new connection just sees the task.
            assert (await remote(pcs, port, "show", job))["state"] == "prepared"
            answer.set()
            async with asyncio.timeout(15):
                while True:
                    line = capsys.readouterr()
                    assert not line.err
                    if ("succeeded" if consent else "Not approved") in line.out:
                        break
                    assert not server.done()
                    await asyncio.sleep(0.05)
            assert await asyncio.to_thread(main, [*prefix, "show", *suffix]) == 0
            out, err = capsys.readouterr()
            assert not err
            observed = json.loads(out)
            assert observed["state"] == ("succeeded" if consent else "prepared")
            assert observed.get("result") == (SAMPLE if consent else None)
            assert "confirmation" not in observed
        finally:
            answer.set()
            await asyncio.to_thread(offline.execute, pcs.mini, "disable")
            assert await asyncio.wait_for(server, 10) == 0
        assert all(sock.fileno() < 0 for sock in island.servers)


@pytest.mark.parametrize("unsupported", [False, True])
async def test_short_report_frames_and_optional_socket_hint(
    pcs, island, job, monkeypatch, unsupported
):
    from acp_gateway.connectors import offline_share

    seen = []
    hints = []
    configure = socket.socket.setsockopt
    streams = offline_share._streams

    async def observe(conn, context):
        reader, writer = await streams(conn, context)
        sock = writer.get_extra_info("socket")
        seen.append(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
        return reader, writer

    async with task_port() as port:

        def option(sock, level, opt, value, *args):
            if (level, opt) == (socket.IPPROTO_TCP, socket.TCP_NODELAY) and sock.getsockname()[
                1
            ] == port:
                hints.append(value)
                if unsupported:
                    raise OSError("no optional hint")
            return configure(sock, level, opt, value, *args)

        monkeypatch.setattr(offline_share, "_streams", observe)
        monkeypatch.setattr(socket.socket, "setsockopt", option)
        grant = offer(pcs, job)
        async with offline_share.share(grant, pcs.local, port):
            result = await remote(pcs, port, "show", job)
    assert result["task_id"] == job and result["state"] == "prepared"
    assert hints == [1]
    assert len(seen) == 1
    if not unsupported:
        assert seen == [1]


@pytest.mark.parametrize("again", ["notice", "shutdown"])
async def test_repeated_loss_keeps_request_until_journal_thread_finishes(
    pcs, job, island, monkeypatch, again
):
    from threading import Event

    from acp_gateway.connectors import mesh_lan, network_change
    from acp_gateway.connectors.offline_share import share

    source = network_change.Changes(lambda: None)
    monkeypatch.setattr(network_change, "listen", lambda: source)
    monkeypatch.setattr(mesh_lan, "_REFRESH", 4)
    grant = offer(pcs, job)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    updated = asyncio.Event()
    release = Event()
    finished = Event()

    def hold(self, peer, command, task, **kw):
        assert self is grant and command == "show" and task == job
        loop.call_soon_threadsafe(started.set)
        if not release.wait(10):
            raise TimeoutError
        finished.set()
        raise ValueError("the grant was closed")

    monkeypatch.setattr(Grant, "perform", hold)
    async with task_port() as port, share(grant, pcs.local, port) as listener:
        refresh = listener.lan._refresh

        async def watch():
            await refresh()
            updated.set()

        monkeypatch.setattr(listener.lan, "_refresh", watch)
        client = asyncio.create_task(remote(pcs, port, "show", job))
        try:
            await asyncio.wait_for(started.wait(), 6)
            current = listener.current
            island.responder = None
            source.changed()
            await asyncio.wait_for(updated.wait(), 2)
            async with asyncio.timeout(2):
                while grant.live():
                    await asyncio.sleep(0)
            assert listener.current is current and listener.serial.locked()
            if again == "notice":
                updated.clear()
                source.changed()
                await asyncio.wait_for(updated.wait(), 2)
            else:
                await listener.lan.close()
            # Allow cancellation to propagate through the waiting task.
            for _ in range(5):
                await asyncio.sleep(0)
            held = listener.current is current and listener.serial.locked()
            assert not finished.is_set()
        finally:
            release.set()
            (result,) = await asyncio.gather(client, return_exceptions=True)
        assert held and finished.is_set()
        assert isinstance(result, ValueError) and "verified" in str(result)
        assert not listener.serial.locked() and listener.current is None
    assert offline.execute(pcs.mini, "show", task_id=job)["state"] == "prepared"
