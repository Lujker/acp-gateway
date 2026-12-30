"""Real loopback UDP, pinned mutual TLS and an independent inner TLS connection.

Only the multicast destination and system interface inventory are substituted.
Never join a real group or bind a wildcard socket during these tests.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors.mesh import MeshNetwork, MeshRefused, MeshUnavailable
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_lan_keys import install, revoke
from fakes.mesh import Identities, local_island, relay_ports, tls_echo

PATH = ("home", "mini")
LAN = {"discovery": "lan"}
LOOP = {"lan_interfaces": [{"name": "test"}]}


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    fleet = Identities(tmp_path_factory.mktemp("lan-nodes"), [PATH])
    pc, relay = [fleet.stores[k] for k in PATH]
    install(relay, "home", source=install(pc, "mini"))
    return pc, relay


@pytest.fixture
def island(monkeypatch):
    return local_island(monkeypatch)


def network(stores, port, url, *, limits=3):
    pc, relay = stores
    home = MeshSettings(
        paths=[PATH], peers={"mini": {**LAN, "port": port}}, lan_interfaces=[{"name": "home"}]
    )
    mini = MeshSettings(
        paths=[PATH], listen={**LAN, "port": port, "max_connections": limits}, **LOOP
    )
    return MeshNetwork(home, pc, "home", url), MeshNetwork(mini, relay, "mini", url)


async def exchange(home, probe=False):
    async with home.mesh.socket(PATH, probe=probe, manual=probe) as s:
        r, w = await asyncio.open_connection(sock=s, ssl=home.trust, server_hostname="localhost")
        try:
            w.write(b"only-on-wire")
            await w.drain()
            assert await asyncio.wait_for(r.readexactly(12), 3) == b"only-on-wire"
        finally:
            w.close()
            await w.wait_closed()


async def until(check):
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.02)


async def test_island_reserves_both_protocols_across_nodes_and_moves(island):
    import socket

    host = island.responder
    other = "127.0.0.3"
    async with relay_ports("home", "mini", island=island, moves=(other,)) as ports:
        assert len(set(ports.values())) == 2
        reserved = dict(island.reserved)
        assert not island.servers and not island.sent
        for address in (host, other):
            for port in ports.values():
                for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
                    with socket.socket(socket.AF_INET, kind) as contender, pytest.raises(OSError):
                        contender.bind((address, port))
                assert reserved[address, port].getsockname() == (address, port)
    assert not island.reserved
    assert all(s.fileno() < 0 for s in reserved.values())


async def test_real_dynamic_path_rediscovered_after_both_ips_change(tmp_path, stores, island):
    async with (
        relay_ports("mini", island=island, moves=("127.0.0.3",)) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        client, relay = network(stores, ports["mini"], url)
        home = SimpleNamespace(mesh=client, trust=trust)
        assert not island.servers and not island.sent
        reserved = dict(island.reserved)
        async with relay.forwarding():
            await exchange(home)
            assert len(island.sent) == 1
            old = island.servers[0]
            assert old is reserved[island.responder, ports["mini"]]
            island.responder = "127.0.0.3"
            island.client = "127.0.0.4"
            await until(lambda: old.fileno() < 0 and len(island.servers) > 1)
            await exchange(home, probe=True)
            assert island.servers[-1] is reserved[island.responder, ports["mini"]]
            assert len(island.sent) == 2
            island.responder = None
            await until(lambda: island.servers[-1].fileno() < 0)
            island.drops = True
            with pytest.raises(MeshUnavailable):
                await exchange(home)
            island.responder = "127.0.0.1"
            island.drops = False
            await until(lambda: island.servers[-1].fileno() >= 0)
            await exchange(home)
        assert seen == [b"only-on-wire"] * 3
        assert all(sock.fileno() < 0 for sock in island.servers)
        assert relay.maintenance_status() == {"running_sessions": 0}


async def test_no_cached_endpoint_when_clients_are_isolated_or_source_moves(
    tmp_path, island, stores
):
    async with (
        relay_ports("mini", island=island) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        client, relay = network(stores, ports["mini"], url)
        home = SimpleNamespace(mesh=client, trust=trust)
        async with relay.forwarding():
            await exchange(home)
            island.drops = True
            with pytest.raises(MeshUnavailable):
                await exchange(home)
            assert 2 <= len(island.sent) <= 3
            island.client = None
            with pytest.raises(MeshUnavailable):
                await exchange(home)
        assert len(seen) == 1


async def test_pinned_static_client_cannot_skip_lan_consent(tmp_path, stores, island):
    async with relay_ports("mini", island=island) as ports, tls_echo(tmp_path) as (url, _, seen):
        _, relay = network(stores, ports["mini"], url)
        static = MeshSettings(
            paths=[PATH], peers={"mini": {"host": "127.0.0.1", "port": ports["mini"]}}
        )
        client = MeshNetwork(static, stores[0], "home", url)
        async with relay.forwarding():
            with pytest.raises(MeshRefused):
                async with client.socket(PATH):
                    pytest.fail("static origin lacked discovery consent")
        assert not island.sent and not seen


async def test_revocation_disallows_new_discovery_but_leaves_static_pins(tmp_path, island):
    fleet = Identities(tmp_path, [PATH])
    pc, relay = [fleet.stores[k] for k in PATH]
    install(relay, "home", source=install(pc, "mini"))
    async with relay_ports("mini", island=island) as ports:
        client, server = network((pc, relay), ports["mini"], "wss://127.0.0.1:1/connect")
        async with server.forwarding():
            revoke(pc, "mini")
            with pytest.raises(MeshRefused):
                async with client.socket(PATH):
                    pytest.fail("revoked client must not dial")
    assert pc.peer("mini") and not island.sent


def test_mesh_check_informs_without_sending_or_enumerating(stores, monkeypatch, capsys):
    from acp_gateway.connectors import mesh_lan

    pc, _ = stores
    config = pc.root.parent / "lan-check.yaml"

    def forbidden(*args, **kw):
        pytest.fail("local validation cannot probe a network")

    monkeypatch.setattr(mesh_lan, "links", forbidden)
    monkeypatch.setattr(mesh_lan, "_listen", forbidden)
    monkeypatch.setattr(mesh_lan, "_destination", forbidden)
    config.write_text(
        json.dumps(
            {
                "data_dir": str(pc.root.parent),
                "connector": {"mesh": {**LOOP, "paths": [PATH], "peers": {"mini": LAN}}},
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--config",
                str(config),
                "mesh",
                "check",
                "--dispatcher-url",
                "wss://desk.example.org/connect",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "LAN" in out and "mini" in out and "not tested" in out


async def test_real_dynamic_reply_cannot_substitute_for_the_expected_tls_pin(
    tmp_path, stores, island
):
    from dataclasses import replace

    other = Identities(tmp_path / "different", [PATH]).stores["mini"]
    async with relay_ports("mini", island=island) as ports:
        client, relay = network(stores, ports["mini"], "wss://127.0.0.1:1/connect")
        wrong = other.contexts("mini", {"home"}, set()).server
        relay.contexts = replace(relay.contexts, server=wrong)
        async with relay.forwarding():
            with pytest.raises(MeshRefused, match="TLS"):
                async with client.socket(PATH):
                    pytest.fail("valid discovery cannot override a certificate mismatch")
            assert len(island.sent) == 1


async def test_dynamic_relay_withdraws_on_maintenance_and_lost_permission(tmp_path, island):
    from acp_gateway.connectors.maintenance import ConnectorMaintenance

    stores = Identities(tmp_path / "active", [PATH]).stores
    pc, relay = map(stores.get, PATH)
    install(relay, "home", source=install(pc, "mini"))
    async with (
        relay_ports("mini", island=island) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        client, server = network((pc, relay), ports["mini"], url)
        maintenance = ConnectorMaintenance([], {})
        server.maintenance = maintenance
        maintenance.services.append(server)
        token = maintenance.apply("prepare")["token"]
        home = SimpleNamespace(mesh=client, trust=trust)
        async with server.forwarding():
            with pytest.raises(MeshUnavailable):
                await exchange(home)
            assert not seen
            maintenance.apply("resume", token)
            await exchange(home)
            async with client.socket(PATH):
                assert server.maintenance_status()["running_sessions"]
                revoke(relay, "home")
                await until(lambda: not server.maintenance_status()["running_sessions"])
                await until(lambda: all(s.fileno() < 0 for s in island.servers))
            with pytest.raises(MeshUnavailable):
                await exchange(home)
        assert len(seen) == 1


async def test_monitor_must_not_multicast_on_direct_connection(stores, island):
    client, _ = network(stores, 8768, "wss://127.0.0.1:1/connect")
    island.drops = True
    client.settings = client.settings.model_copy(update={"probe_interval_seconds": 60})
    for _ in range(2):
        client.history._last = None
        await client.history.check_one(client, 0, None)
    assert not island.sent


async def test_background_probe_cannot_trigger_discovery_at_a_later_hop(tmp_path, island):
    path = ("work", "home", "mini")
    stores = Identities(tmp_path / "transit", [path]).stores
    install(stores["home"], "mini", source=install(stores["mini"], "home"))
    async with (
        relay_ports("home", "mini", island=island) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        lan = {**LAN, "port": ports["mini"]}
        static = {"host": "127.0.0.1", "port": ports["home"]}

        def mesh(node, **kw):
            return MeshNetwork(MeshSettings(paths=[path], **kw), stores[node], node, url)

        client = mesh("work", peers={"home": static})
        mid = mesh("home", listen=static, peers={"mini": lan}, lan_interfaces=[{"name": "home"}])
        last = mesh("mini", listen=lan, **LOOP)
        async with last.forwarding(), mid.forwarding():
            with pytest.raises(MeshUnavailable) as failed:
                async with client.socket(path, probe=True):
                    pytest.fail("background probe discovered a remote neighbor")
            assert failed.value.reason == "probe-unsupported"
            assert not island.sent
            async with client.socket(path, probe=True, manual=True) as sock:
                reader, writer = await asyncio.open_connection(
                    sock=sock, ssl=trust, server_hostname="localhost"
                )
                try:
                    writer.write(b"only-on-wire")
                    await writer.drain()
                    assert await asyncio.wait_for(reader.readexactly(12), 3) == b"only-on-wire"
                finally:
                    writer.close()
                    await writer.wait_closed()
            assert island.sent == [ports["mini"]] and seen == [b"only-on-wire"]


async def test_lan_notice_rebinds_before_timer_without_triggering_a_probe(
    tmp_path, stores, island, monkeypatch
):
    from acp_gateway.connectors import mesh_lan, network_change

    source = network_change.Changes(lambda: None)
    monkeypatch.setattr(network_change, "listen", lambda: source)
    monkeypatch.setattr(mesh_lan, "_REFRESH", 4)
    async with (
        relay_ports("mini", island=island, moves=("127.0.0.3",)) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        client, relay = network(stores, ports["mini"], url)
        async with relay.forwarding():
            first = island.servers[0]
            island.responder = None
            source.changed()
            async with asyncio.timeout(1.5):
                await until(lambda: first.fileno() < 0)
            island.responder = "127.0.0.3"
            island.client = "127.0.0.4"
            source.changed()
            async with asyncio.timeout(1.5):
                await until(lambda: len(island.servers) == 2)
            assert not island.sent and not seen
            await exchange(SimpleNamespace(mesh=client, trust=trust))
            assert island.sent == [ports["mini"]] and seen == [b"only-on-wire"]
        assert all(sock.fileno() < 0 for sock in island.servers)


async def test_priority_does_not_wait_for_silent_backup_before_mutual_tls(
    tmp_path, stores, island, monkeypatch
):
    """The preferred interface uses real UDP, TCP and TLS. No second route is opened."""
    from ipaddress import IPv4Interface

    from acp_gateway.connectors import mesh_lan as lan

    pending = asyncio.Event()
    finished = []
    quiet = lan.Link("standby", IPv4Interface("127.0.1.2/24"), 7)
    active = lan.Link("home", IPv4Interface(island.client + "/24"), 0)
    local = lan.links
    lookup = lan._discover

    def inventory(names):
        return [active, quiet] if names[0].name == "home" else local(names)

    async def find(link, pair, port, clock):
        if link == quiet:
            pending.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.append(link)
        await pending.wait()
        return await lookup(link, pair, port, clock)

    monkeypatch.setattr(lan, "links", inventory)
    monkeypatch.setattr(lan, "_discover", find)
    async with (
        relay_ports("mini", island=island) as ports,
        tls_echo(tmp_path) as (url, trust, seen),
    ):
        client, relay = network(stores, ports["mini"], url)
        async with relay.forwarding():
            await asyncio.wait_for(exchange(SimpleNamespace(mesh=client, trust=trust)), 5)
            assert finished == [quiet]
        assert seen == [b"only-on-wire"]
        assert island.sent == [ports["mini"]]
        assert relay.maintenance_status() == {"running_sessions": 0}
        assert all(sock.fileno() < 0 for sock in island.servers)
