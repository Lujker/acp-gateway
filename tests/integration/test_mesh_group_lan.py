"""Explicit discovery inside an approved group. Only temporary loopback ports."""

import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import mesh_group_lan as live
from acp_gateway.connectors import mesh_group_store as clock
from acp_gateway.connectors import mesh_lan_keys as manual
from acp_gateway.connectors import mesh_link_exchange as exchange
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.control import read_credential
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.mesh import MeshNetwork, MeshRefused
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Store
from fakes.mesh import local_island, relay_ports, tls_echo
from integration.test_mesh_lan_network import until
from unit.test_mesh_link_exchange import complete, database, location, pin
from unit.test_mesh_membership import NOW, full, pair


def source(cfg):
    launch = ConnectorLaunch.from_saved(cfg)
    return live.Source.bind(cfg, launch, read_credential(launch.token_file))


def configs(path, port, *, group="home"):
    peer = {"discovery": "group", "group": group, "port": port}
    left = MeshSettings(paths=[path], peers={path[1]: peer}, lan_interfaces=[{"name": "home"}])
    right = MeshSettings(paths=[path], listen=peer, lan_interfaces=[{"name": "test"}])
    return left, right


def change_target(cfg, url):
    state = cfg.config_path.parent / "setup.json"
    values = json.loads(state.read_bytes())
    values["connection"]["dispatcher_url"] = url
    state.write_text(json.dumps(values), encoding="utf-8")
    return load_config(cfg.config_path)


@pytest.fixture
async def net(tmp_path, monkeypatch):
    virtual = [NOW, 10**12]
    monkeypatch.setattr(clock, "now", lambda: virtual[0])
    monkeypatch.setattr(offline_clock, "tick", lambda: virtual[1])
    island = local_island(monkeypatch)
    monkeypatch.setattr(live, "CHECK_INTERVAL", 0.05)
    for n in ("dispatcher", "desk", "mini"):
        (tmp_path / n).mkdir(mode=0o700)
    db = tmp_path / "dispatcher"
    async with tls_echo(tmp_path) as (url, trust, seen):
        with closing(Store.open_in(db)) as registry:
            ps = PairingService(registry, boundary=db / "pairing-boundary.json")
            server = (ps, ps.bootstrap([])["owner_id"])
            desk = change_target(pair(server, tmp_path / "desk"), url)
            mini = change_target(pair(server, tmp_path / "mini"), url)
            a, b = groups.identity(desk), groups.identity(mini)
            path = (a.device.computer, b.device.computer)
            p = SimpleNamespace(
                data=db,
                desk=desk,
                mini=mini,
                x=a.device,
                y=b.device,
                client=path[0],
                relay=path[1],
                path=path,
                clock=virtual,
                url=url,
                seen=seen,
                trust=trust,
                island=island,
                participants=((a, ("worker",)), (b, ("relay",))),
            )
            p.a, p.b = pin(p)
            p.grant = full(p)
            p.ready = complete(p)
            p.src, p.dst = source(desk), source(mini)
            async with relay_ports(p.relay, island=island, moves=("127.0.0.3",)) as ports:
                p.port = ports[p.relay]
                p.left, p.right = configs(path, p.port)
                yield p


def endpoints(p):
    return (
        MeshNetwork(p.left, p.a, p.client, p.url, group_source=p.src),
        MeshNetwork(p.right, p.b, p.relay, p.url, group_source=p.dst),
    )


async def round_trip(p, client):
    async with client.socket(p.path) as sock:
        reader, writer = await asyncio.open_connection(
            sock=sock, ssl=p.trust, server_hostname="localhost"
        )
        try:
            writer.write(b"only-on-wire")
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(12), 4) == b"only-on-wire"
        finally:
            writer.close()
            await writer.wait_closed()


def test_group_lan_needs_a_name_and_a_single_direction():
    for peer in (
        {"discovery": "group"},
        {"discovery": "group", "group": None},
        {"discovery": "group", "group": "acpc_" + "z" * 43},
        {"discovery": "lan", "group": "home"},
        {"host": "127.0.0.1", "group": "home"},
        {"discovery": "group", "group": "bad/name"},
    ):
        with pytest.raises(ValueError):
            MeshSettings(paths=[["a", "b"]], peers={"b": peer}, lan_interfaces=[{"name": "x"}])
    left, right = configs(("a", "b"), 8768)
    assert left.group_pairs("a") == {"b": ("home", False)}
    assert right.group_pairs("b") == {"a": ("home", True)}
    base = dict(paths=[["a", "b"], ["b", "a"]], lan_interfaces=[{"name": "x"}])
    ambiguous = MeshSettings(peers=left.peers, listen=right.listen, **base)
    with pytest.raises(ValueError):
        ambiguous.neighbors("a")


async def test_real_group_lookup_moves_both_addresses_and_does_not_announce(net):
    p = net
    client, relay = endpoints(p)
    assert not p.island.sent and not p.island.servers
    async with relay.forwarding():
        assert not p.island.sent
        await round_trip(p, client)
        assert len(p.island.sent) == 1
        old = p.island.servers[0]
        p.island.responder = "127.0.0.3"
        p.island.client = "127.0.0.4"
        await until(lambda: old.fileno() < 0 and len(p.island.servers) > 1)
        await round_trip(p, client)
        assert len(p.island.sent) == 2
    assert len(p.seen) == 2 and all(s.fileno() < 0 for s in p.island.servers)
    assert not list(p.a.root.glob("lan-*.key"))


async def test_matching_manual_file_cannot_substitute_for_group_or_another_launch(net):
    p = net
    manual.install(p.b, p.client, source=manual.install(p.a, p.relay))
    old = manual.load(p.a, p.relay)
    wrong, _ = configs(p.path, p.port, group="elsewhere")
    launch = ConnectorLaunch.from_saved(p.desk)
    shifted = replace(launch, dispatcher_url="wss://another.example.org/connect")
    key = read_credential(launch.token_file)
    for settings, enrollment, url in [
        (p.left, None, p.url),
        (wrong, p.src, p.url),
        (p.left, p.dst, p.url),
        (p.left, p.src, shifted.dispatcher_url),
        (p.left, live.Source.bind(p.desk, shifted, key), p.url),
        (p.left, live.Source.bind(p.desk, launch, "acpc_" + "X" * 43), p.url),
    ]:
        mesh = MeshNetwork(settings, p.a, p.client, url, group_source=enrollment)
        assert p.relay not in mesh.discovery.pairs
        with pytest.raises(MeshRefused):
            async with mesh.socket(p.path):
                pytest.fail("unavailable group must not try a different pair")
    exchange.revoke(p.desk, "home", p.relay)
    assert p.relay not in endpoints(p)[0].discovery.pairs
    assert old.current() and not p.island.sent
    manual_settings = MeshSettings(
        paths=[p.path],
        peers={p.relay: {"discovery": "lan", "port": p.port}},
        lan_interfaces=[{"name": "home"}],
    )
    mesh = MeshNetwork(manual_settings, p.a, p.client, p.url)
    assert mesh.discovery.require(p.relay).secret == old.secret


async def test_status_reads_do_not_revoke_but_withdrawal_stops_cached_permit(net, monkeypatch):
    p = net
    client, relay = endpoints(p)
    pinned = client.discovery.require(p.relay)
    assert "secret" not in repr(pinned) and pinned.secret.hex() not in repr(pinned)
    for _ in range(3):
        p.clock[1] += 100
        assert groups.status(p.desk, "home")["state"] == "active"
        assert pinned.current()
    with monkeypatch.context() as patch:

        def no_db(*a, **kw):
            pytest.fail("steady permissions must not reopen SQLite per packet")

        patch.setattr(sqlite3, "connect", no_db)
        assert all(pinned.current() for _ in range(50))
    retained = p.island
    exchange.revoke(p.desk, "home", p.relay)
    assert not pinned.current()
    with pytest.raises(MeshRefused):
        async with client.socket(p.path):
            pytest.fail("stale pin survived withdrawal")
    assert relay.discovery.require(p.client).current()
    assert not retained.sent


@pytest.mark.parametrize(
    "event",
    ["leave", "rotate", "retire", "elapsed", "wall", "reset", "pin", "setup", "credential", "db"],
)
async def test_cached_member_expires_or_loses_its_actual_enrollment(net, event, tmp_path):
    p = net
    client = MeshNetwork(p.left, p.a, p.client, p.url, group_source=p.src)
    checked = client.discovery.require(p.relay)
    if event == "leave":
        groups.leave(location(p.desk), "home")
    elif event == "rotate":
        full(p)
        complete(p)
    elif event == "retire":
        groups.apply(p.desk, groups.retire(p.data, "home"))
    elif event == "elapsed":
        p.clock[1] += 1800 * offline_clock.NS
    elif event == "wall":
        p.clock[0] += 1800
    elif event == "reset":
        p.clock[1] -= 1
    elif event == "pin":
        p.a._peer_path(p.relay).unlink()
    elif event == "setup":
        change_target(p.desk, "wss://other.example.org/connect")
    elif event == "credential":
        (p.desk.config_path.parent / "computer.key").write_text(
            "acpc_" + "Z" * 43, encoding="ascii"
        )
    else:
        db = database(location(p.desk))
        previous = tmp_path / "backup"
        shutil.copyfile(db, previous)
        exchange.revoke(p.desk, "home", p.relay)
        shutil.copyfile(previous, db)
    assert not checked.current()
    p.clock[0] = NOW
    p.clock[1] = 10**12
    assert not checked.current()
    assert not p.island.sent


@pytest.mark.parametrize("side", ["local", "remote"])
async def test_withdrawal_closes_idle_stream_on_each_end(net, side):
    p = net
    client, relay = endpoints(p)
    async with relay.forwarding():
        async with client.socket(p.path) as sock:
            loop = asyncio.get_running_loop()
            if side == "local":
                await asyncio.to_thread(exchange.revoke, p.desk, "home", p.relay)
            else:
                await asyncio.to_thread(exchange.revoke, p.mini, "home", p.client)
            assert await asyncio.wait_for(loop.sock_recv(sock, 1), 4) == b""
        if side == "remote":
            await until(lambda: all(s.fileno() < 0 for s in p.island.servers))
    assert not p.seen


async def test_offline_cli_and_real_connector_launch_select_only_the_saved_identity(
    net, monkeypatch, capsys
):
    from acp_gateway.cli.main import main

    p = net
    path = p.desk.config_path
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["updates"] = {"enabled": False}
    settings["connector"] = {"mesh": p.left.model_dump(mode="json", exclude_none=True)}
    path.write_text(json.dumps(settings), encoding="utf-8")
    config = ["--config", str(path)]
    assert main([*config, "mesh", "check"]) == 0
    out = capsys.readouterr()
    assert f"pinned peer {p.relay} · group home" in out.out
    assert "acpc_" not in out.out + out.err
    assert main([*config, "mesh", "check", "--dispatcher-url", p.url]) == 1
    assert "saved connection" in capsys.readouterr().err
    captured = []

    async def no_service(url, **kwargs):
        captured.append((url, kwargs["mesh"]))

    monkeypatch.setattr("acp_gateway.connectors.commands.run_connector", no_service)
    # asyncio.run is in a worker. Never change the test runner's real signal handlers.
    loop_type = type(asyncio.get_running_loop())
    for method in ("add_signal_handler", "remove_signal_handler"):
        monkeypatch.setattr(loop_type, method, lambda *a, **kw: None, raising=False)
    args = ConnectorLaunch.from_saved(p.desk).arguments()
    assert await asyncio.to_thread(main, [*config, *args]) == 0
    url, mesh = captured.pop()
    assert url == p.url and mesh.discovery.require(p.relay).current()
    exchange.revoke(p.desk, "home", p.relay)
    assert main([*config, "mesh", "check"]) == 1
    assert await asyncio.to_thread(main, [*config, *args]) == 0
    url, mesh = captured.pop()
    assert url == p.url and not mesh.discovery.pairs
    assert not p.island.sent and not p.island.servers


async def test_withdrawal_during_upstream_setup_must_deny_without_a_reconnect(net, monkeypatch):
    p = net
    client, relay = endpoints(p)
    before = relay._upstream
    attempts = []

    async def withdrawn(path, *a, **kw):
        attempts.append(1)
        result = await before(path, *a, **kw)
        # No watcher tick during the synchronous local change.
        exchange.revoke(p.mini, "home", p.client)
        return result

    monkeypatch.setattr(relay, "_upstream", withdrawn)
    async with relay.forwarding():
        with pytest.raises(MeshRefused):
            async with client.socket(p.path):
                pytest.fail("admission outlived local withdrawal")
    assert len(attempts) == 1 and len(p.island.sent) == 1 and not p.seen


async def test_no_second_lan_probe_after_local_withdrawal(net, monkeypatch):
    from acp_gateway.connectors import mesh_lan

    p = net
    client, _ = endpoints(p)
    original = mesh_lan._destination

    def withdrawn(port):
        exchange.revoke(p.desk, "home", p.relay)
        return original(port)

    p.island.drops = True
    monkeypatch.setattr(mesh_lan, "_destination", withdrawn)
    with pytest.raises(MeshRefused):
        async with client.socket(p.path):
            pytest.fail("invalid local discovery grant")
    assert len(p.island.sent) == 1 and not p.seen


async def test_commit_in_progress_denies_new_use_without_losing_the_existing_pair(net, monkeypatch):
    from acp_gateway.connectors import offline_storage

    p = net
    client, _ = endpoints(p)
    permit = client.discovery.require(p.relay)
    activity = []
    original = offline_storage._write_witness

    def before_witness(fd, data):
        activity.append(permit.current())
        original(fd, data)

    p.clock[1] += 1
    monkeypatch.setattr(offline_storage, "_write_witness", before_witness)
    assert groups.status(p.desk, "home")["state"] == "active"
    assert activity == [False]
    assert permit.current()

    with closing(sqlite3.connect(database(location(p.desk)))) as held:
        held.execute("BEGIN EXCLUSIVE")
        # A concurrent writer may update the file before releasing SQLite.
        permit.guard.snapshot = (*permit.guard.snapshot[:-1], -1)
        assert not permit.current()
        held.rollback()
    assert permit.current()
    async with endpoints(p)[1].forwarding():
        await round_trip(p, client)


@pytest.mark.parametrize("event", ["pin", "clock", "token", "expiry"])
async def test_observed_local_loss_survives_restore_even_while_the_ledger_is_busy(net, event):
    p = net
    client, _ = endpoints(p)
    checked = client.discovery.require(p.relay)
    where = p.a._peer_path(p.relay) if event == "pin" else p.src.launch.token_file
    before = where.read_bytes()
    with clock.open_groups(location(p.desk)):
        if event == "clock":
            p.clock[0] -= 1
        elif event == "expiry":
            p.clock[1] += 1800 * offline_clock.NS
        else:
            where.unlink()
        assert not checked.current()
        if event in ("pin", "token"):
            where.write_bytes(before)
            where.chmod(0o600)
        p.clock[:] = [NOW, 10**12]
    again = MeshNetwork(p.left, p.a, p.client, p.url, group_source=source(p.desk))
    assert p.relay not in again.discovery.pairs
    with pytest.raises(ValueError):
        exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    if event in ("clock", "expiry"):
        assert groups.status(p.desk, "home")["state"] == "expired"
    else:
        assert exchange.status(p.desk, "home", p.relay)["state"] == "revoked"
    assert not p.island.sent


async def test_withdrawal_after_acceptance_closes_before_inner_tls_no_callback_exception(
    net, monkeypatch
):
    p = net
    client, relay = endpoints(p)
    # The echo only records complete TLS exchanges. Count the initial bytes at
    # the relay too, so leaking a partial ClientHello cannot pass unnoticed.
    upstream = relay._upstream
    exits = []
    writes = []

    async def observe(path, *args, **kwargs):
        reader, writer = await upstream(path, *args, **kwargs)
        exits.append(writer)
        send = writer.write

        def write(data):
            writes.append(len(data))
            send(data)

        monkeypatch.setattr(writer, "write", write)
        return reader, writer

    monkeypatch.setattr(relay, "_upstream", observe)
    loop = asyncio.get_running_loop()
    errors = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: errors.append(context))
    try:
        async with relay.forwarding():
            async with client.socket(p.path) as sock:
                exchange.revoke(p.mini, "home", p.client)
                await loop.sock_sendall(sock, b"\x16\x03\x03\x00\x02\x01")
                assert not await asyncio.wait_for(loop.sock_recv(sock, 1), 4)
            await until(lambda: not relay._active)
        assert len(exits) == 1 and exits[0].is_closing()
        assert not writes and not errors and not p.seen
    finally:
        loop.set_exception_handler(previous)


async def test_temporary_commit_waits_only_for_an_existing_stream(net, monkeypatch):
    from acp_gateway.connectors.mesh import _watch_permissions

    p = net
    client, _ = endpoints(p)
    permit = client.discovery.require(p.relay)
    saved = permit.guard._saved
    touched = asyncio.Event()

    def changing(*a):
        touched.set()
        raise live._Changing

    with monkeypatch.context() as patch:
        patch.setattr(permit.guard, "_saved", changing)
        task = asyncio.create_task(_watch_permissions((permit,)))
        await asyncio.wait_for(touched.wait(), 2)
        with pytest.raises(ValueError):
            client.discovery.require(p.relay)
        assert not task.done()
    try:
        assert permit.guard._saved == saved
        await until(lambda: permit.guard.changing is None)
        assert not task.done()
        monkeypatch.setattr(permit.guard, "_saved", changing)
        await asyncio.wait_for(task, 2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert not p.island.sent


async def test_old_guard_and_delayed_stop_cannot_revoke_the_next_revision(net):
    p = net
    client, _ = endpoints(p)
    first = client.discovery.require(p.relay)
    full(p)
    complete(p)
    newer = exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    assert newer != first.secret
    p.clock[1] -= 1
    assert not first.current()
    p.clock[1] += 1
    pairs = endpoints(p)[0].discovery
    assert pairs.require(p.relay).secret == newer
    assert not list((location(p.desk) / "groups").glob(".discovery-stop-*"))


async def test_stop_survives_interrupted_witness_then_erases_material(net, monkeypatch):
    from acp_gateway.connectors import offline_storage
    from unit.test_mesh_link_exchange import records

    p = net
    client, _ = endpoints(p)
    checked = client.discovery.require(p.relay)
    pin = p.a._peer_path(p.relay)
    pin.rename(temp := pin.with_suffix(".missing"))
    assert not checked.current()
    temp.rename(pin)
    root = location(p.desk) / "groups"
    (marker,) = root.glob(".discovery-stop-*")
    assert marker.stat().st_size == 0

    def fail(*a):
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(offline_storage, "_write_witness", fail)
        with pytest.raises(ValueError):
            exchange.status(p.desk, "home", p.relay)
    assert marker.exists()
    assert exchange.status(p.desk, "home", p.relay)["state"] == "revoked"
    assert not marker.exists() and records(location(p.desk)) == [("revoked", None)]
    assert not p.island.sent
