"""No configured endpoint or path can be replaced by an incoming peer."""

import asyncio
import socket
import ssl

import pytest

from acp_gateway.connectors.maintenance import ConnectorMaintenance, can_reserve
from acp_gateway.connectors.mesh import MeshRefused, MeshUnavailable
from fakes.mesh import Identities, relay_ports, tls_echo

SHORT = ("work", "mini")
LONG = ("work", "mini", "exit")
MAXIMUM = ("work", "mini", "exit", "last")


@pytest.fixture(scope="module")
def ids(tmp_path_factory):
    return Identities(tmp_path_factory.mktemp("mesh"), [SHORT, LONG, MAXIMUM])


@pytest.fixture
async def ports():
    async with relay_ports(*MAXIMUM[1:]) as reserved:
        yield reserved


async def test_mesh_ports_reserved_before_any_relay_starts(ports):
    assert len(set(ports.values())) == len(MAXIMUM) - 1
    for port in ports.values():
        with socket.socket() as contender, pytest.raises(OSError):
            contender.bind(("127.0.0.1", port))


@pytest.mark.parametrize("path", [SHORT, LONG, MAXIMUM])
async def test_fixed_destination_end_to_end_tls(tmp_path, ids, ports, path):
    async with (
        tls_echo(tmp_path) as (url, trust, seen),
        ids.path(path, ports, url) as (client, relays),
        client.socket(path) as sock,
    ):
        assert all(relay.maintenance_status()["running_sessions"] == 1 for relay in relays)
        reader, writer = await asyncio.open_connection(
            sock=sock, ssl=trust, server_hostname="localhost"
        )
        try:
            writer.write(b"only-on-wire")
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(12), 3) == b"only-on-wire"
            assert seen == [b"only-on-wire"]
        finally:
            writer.close()
            await writer.wait_closed()
    assert all(not relay.maintenance_status()["running_sessions"] for relay in relays)


async def test_path_disagreement_fails_closed_before_dial(ids, ports, monkeypatch):
    endpoint = "wss://dispatcher.example.org/connect"
    relay = ids.network("mini", [SHORT], ports, endpoint)

    async def never(*args, **kwargs):
        pytest.fail("A peer tried to choose a destination")

    monkeypatch.setattr(relay, "_upstream", never)
    async with relay.forwarding():
        for path, url in [
            (SHORT, endpoint + "/other"),
            (SHORT, "wss://unlisted.example.org/connect"),
            (LONG, endpoint),
        ]:
            client = ids.network("work", [path], ports, url)
            with pytest.raises(MeshRefused):
                async with client.socket(path):
                    pytest.fail("mismatched route accepted")
        with pytest.raises(MeshRefused):
            async with client.socket(("work", "unknown")):
                pytest.fail("non-configured origin")


async def test_only_tls_bytes_reach_dispatcher(ids, ports):
    observed = []
    closed = asyncio.Event()

    async def sink(reader, writer):
        observed.append(await reader.read())
        writer.close()
        closed.set()

    async with await asyncio.start_server(sink, "127.0.0.1", 0) as srv:
        url = f"wss://127.0.0.1:{srv.sockets[0].getsockname()[1]}/connect"
        async with ids.path(SHORT, ports, url) as (client, _), client.socket(SHORT) as sock:
            await asyncio.get_running_loop().sock_sendall(sock, b"GET / HTTP/1.1\r\n")
            await asyncio.wait_for(closed.wait(), 3)
    assert observed == [b""]


async def test_bad_path_malformed_and_oversize_are_refused(ids, ports, monkeypatch):
    url = "wss://desk.example.org/connect"
    async with ids.path(SHORT, ports, url) as (client, relays):
        attempts = []

        async def never(*args, **kwargs):
            attempts.append(True)
            raise AssertionError

        monkeypatch.setattr(relays[0], "_upstream", never)
        for attack in [b"work,mini\n", b"x" * 4096 + b"\n", b"\x00\xff\n"]:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", ports["mini"], ssl=client.contexts.clients["mini"]
            )
            writer.write(attack)
            await writer.drain()
            answer = await asyncio.wait_for(reader.readline(), 3)
            assert answer == b"REFUSED\n"
            writer.close()
            await writer.wait_closed()
        assert attempts == []


async def test_bad_tls_peer_same_id_and_unsigned_caller(ids, ports, tmp_path):
    url = "wss://desk.example.org/connect"
    other = Identities(tmp_path, [SHORT])
    async with ids.path(SHORT, ports, url) as (client, _):
        impostor = other.network("work", [SHORT], ports, url)
        with pytest.raises(MeshRefused):
            async with impostor.socket(SHORT):
                pytest.fail("foreign relay")
        # Give the impostor the *real* server certificate, not the client's key.
        impostor.contexts.clients["mini"].load_verify_locations(
            cafile=ids.stores["mini"].public_path
        )
        with pytest.raises(MeshRefused):
            async with impostor.socket(SHORT):
                pytest.fail("foreign client")
        context = ssl.create_default_context(cafile=ids.stores["mini"].public_path)
        context.check_hostname = False
        context.set_alpn_protocols(["acpgw-mesh/1"])
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", ports["mini"], ssl=context)
            try:
                assert not await asyncio.wait_for(reader.read(200), 3)
            finally:
                writer.close()
        except (ssl.SSLError, ConnectionError):
            pass
        assert client.routes == (SHORT,)


async def test_admission_capacity_and_shutdown(tmp_path, ids, ports):
    maintenance = ConnectorMaintenance([], {})
    async with tls_echo(tmp_path) as (url, _, seen):
        relay = ids.network("mini", [SHORT], ports, url, maintenance=maintenance, limit=1)
        client = ids.network("work", [SHORT], ports, url)
        with pytest.raises(MeshUnavailable):
            async with client.socket(SHORT):
                pytest.fail("closed port")
        async with relay.forwarding():
            maintenance.token = "reserved"
            with pytest.raises(MeshUnavailable):
                async with client.socket(SHORT):
                    pytest.fail("reserved")
            maintenance.token = None
            async with client.socket(SHORT):
                assert not can_reserve(maintenance.status())
                with pytest.raises(MeshUnavailable):
                    async with client.socket(SHORT):
                        pytest.fail("over capacity")
        assert can_reserve(maintenance.status())
        assert not seen


def test_mesh_requires_wss_and_exact_computer(ids, ports):
    for url in ("ws://127.0.0.1:8766/connect", "wss://tok@host.test/connect"):
        with pytest.raises(ValueError):
            ids.network("work", [SHORT], ports, url)


@pytest.mark.parametrize(
    ("lost", "expected", "count"),
    [
        (True, MeshUnavailable, 2),
        (False, MeshRefused, 1),
    ],
)
async def test_mesh_upstream_loss_bounded_and_denial_final(
    ids, ports, monkeypatch, lost, expected, count
):
    url = "wss://desk.example.org/connect"
    async with ids.path(SHORT, ports, url) as (client, relays):
        requests = []

        async def stopped(path):
            requests.append(path)
            if lost:
                raise asyncio.CancelledError
            raise MeshRefused("upstream refused this path")

        monkeypatch.setattr(relays[0], "_upstream", stopped)
        with pytest.raises(expected):
            async with client.socket(SHORT):
                pytest.fail("unavailable path opened")
        assert requests == [SHORT] * count


async def test_mesh_partial_or_unconfirmed_reply_does_not_authorize_another_path(ids, ports):
    url = "wss://desk.example.org/connect"
    client = ids.network("work", [SHORT], ports, url)
    identity = ids.stores["mini"]
    ctx = identity.contexts("mini", {"work"}, set()).server
    attempts = []
    answers = [b"OK\n", b"REF", b"", b""]

    async def resetting(reader, writer):
        try:
            attempts.append(await reader.readline())
            writer.write(answers.pop(0))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(resetting, "127.0.0.1", ports["mini"], ssl=ctx):
        for count in (1, 2, 4):
            with pytest.raises(MeshRefused):
                async with client.socket(SHORT):
                    pytest.fail("incomplete path admitted")
            assert len(attempts) == count
    assert len(set(attempts)) == 1


async def test_busy_relay_and_failed_exit_have_different_hops_without_displacing_a_stream(
    tmp_path, ids, ports, monkeypatch
):
    from acp_gateway.connectors.mesh_probes import measure_route

    async with tls_echo(tmp_path) as (url, trust, seen):
        exit_node = ids.network("exit", [LONG], ports, url, limit=1)
        mini = ids.network("mini", [LONG], ports, url)
        leaf = ids.network("work", [LONG], ports, url)
        async with exit_node.forwarding(), mini.forwarding():
            async with leaf.socket(LONG) as sock:
                reader, writer = await asyncio.open_connection(
                    sock=sock, ssl=trust, server_hostname="localhost"
                )
                try:
                    assert await measure_route(leaf, 1, None) == (None, "relay-busy", 2)
                    assert len(exit_node._active) == 1
                    writer.write(b"only-on-wire")
                    await writer.drain()
                    assert await asyncio.wait_for(reader.readexactly(12), 3) == b"only-on-wire"
                    assert seen == [b"only-on-wire"]
                finally:
                    writer.close()
                    await writer.wait_closed()
            from integration.test_connector_resume import eventually

            await eventually(lambda: not exit_node._active)
            original = asyncio.open_connection

            async def fail_at_exit(host=None, port=None, **options):
                if host and not options.get("ssl"):
                    raise ConnectionRefusedError("private address")
                return await original(host, port, **options)

            monkeypatch.setattr(asyncio, "open_connection", fail_at_exit)
            assert await measure_route(leaf, 1, None) == (None, "exit-down", 2)


async def test_legacy_relay_failure_stays_ambiguous_and_unknown_suffix_is_ignored(
    ids, ports, monkeypatch
):
    from acp_gateway.connectors.mesh_probes import measure_route

    url = "wss://desk.example.org/connect"
    mini = ids.network("mini", [SHORT], ports, url)
    leaf = ids.network("work", [SHORT], ports, url)
    suffix = b""

    async def old_server(reader, writer):
        await reader.readline()
        writer.write(b"ROUTING\nUNAVAILABLE\n" + suffix)
        await writer.drain()

    monkeypatch.setattr(mini, "_serve", old_server)
    async with mini.forwarding():
        for extra in (b"", b"ACPGW/1 BUSY 3\n", b"unknown private detail\n", b"ACPGW/1 EXIT 0\n"):
            suffix = extra
            assert await measure_route(leaf, 1, None) == (None, "relay-down", None)


async def test_active_registration_preempts_a_probe_but_never_another_worker(
    tmp_path, ids, ports, monkeypatch
):
    from acp_gateway.connectors import mesh_probes

    waiting = asyncio.Event()
    release = asyncio.Event()

    async def stalled(url, *, options):
        waiting.set()
        await release.wait()
        return 401, "auth-required"

    monkeypatch.setattr(mesh_probes, "wss_check", stalled)
    async with tls_echo(tmp_path) as (url, trust, seen):
        leaf = ids.network("work", [LONG], ports, url)
        exit_node = ids.network("exit", [LONG], ports, url, limit=1)
        mini = ids.network("mini", [LONG], ports, url, limit=2)
        async with exit_node.forwarding(), mini.forwarding():
            probe = asyncio.create_task(mesh_probes.measure_route(leaf, 1, None))
            try:
                await asyncio.wait_for(waiting.wait(), 3)
                assert len(exit_node._active) == 1
                async with leaf.socket(LONG) as sock:
                    reader, writer = await asyncio.open_connection(
                        sock=sock, ssl=trust, server_hostname="localhost"
                    )
                    try:
                        with pytest.raises(MeshUnavailable):
                            async with leaf.socket(LONG):
                                pytest.fail("another worker displaced existing work")
                        writer.write(b"only-on-wire")
                        await writer.drain()
                        assert await asyncio.wait_for(reader.readexactly(12), 3) == b"only-on-wire"
                        assert seen == [b"only-on-wire"]
                    finally:
                        writer.close()
                        await writer.wait_closed()
            finally:
                release.set()
                await asyncio.gather(probe, return_exceptions=True)


async def test_incomplete_authenticated_request_is_not_a_trust_refusal(ids, ports):
    from integration.test_connector_resume import eventually

    endpoint = "wss://desk.example.org/connect"
    mini = ids.network("mini", [SHORT], ports, endpoint)
    leaf = ids.network("work", [SHORT], ports, endpoint)
    async with mini.forwarding():
        _, writer = await asyncio.open_connection(
            "127.0.0.1", ports["mini"], ssl=leaf.contexts.clients["mini"]
        )
        await eventually(lambda: mini._active)
        writer.close()
        await writer.wait_closed()
        await eventually(lambda: not mini._active)
        assert mini.history.refused_at is None
        wrong = ids.network("work", [SHORT], ports, endpoint + "/bad")
        with pytest.raises(MeshRefused):
            async with wrong.socket(SHORT):
                pytest.fail("wrong route accepted")
        assert mini.history.refused_at is not None


async def test_old_neighbor_can_forward_work_without_supporting_new_checks(tmp_path, ids, ports):
    from acp_gateway.connectors.mesh_probes import measure_route
    from integration.test_connector_resume import eventually

    async with tls_echo(tmp_path) as (url, trust, seen):
        mini = ids.network("mini", [SHORT], ports, url, limit=1)
        leaf = ids.network("work", [SHORT], ports, url)
        mini.contexts.server.set_alpn_protocols(["acpgw-mesh/1"])
        async with mini.forwarding():
            assert await measure_route(leaf, 1, None) == (None, "probe-unsupported", 1)
            assert not seen
            await eventually(lambda: not mini._active)
            async with leaf.socket(SHORT) as sock:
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
            assert seen == [b"only-on-wire"]
