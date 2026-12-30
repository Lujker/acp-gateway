"""A local discovery grant can end while the direct WSS route is down."""

import asyncio

import pytest

from fakes.certs import fingerprint
from fakes.mesh import local_island
from integration.test_connector_resume import eventually, note
from integration.test_mesh_control import fleet as fleet
from integration.test_mesh_control import hello
from integration.test_mesh_control import identities as identities
from integration.test_mesh_control import mesh_registry_path as mesh_registry_path
from integration.test_mesh_group_lan import endpoints
from integration.test_mesh_group_lan import net as net


def _optional_group(f, identities):
    from acp_gateway.connectors.mesh import MeshNetwork
    from acp_gateway.connectors.mesh_config import MeshSettings

    return MeshNetwork(
        MeshSettings(
            paths=[["work", "mini"], ["work", "entry", "exit"]],
            peers={
                "mini": {"discovery": "group", "group": "home", "port": f.ports["mini"]},
                "entry": {"host": "127.0.0.1", "port": f.ports["entry"]},
            },
            lan_interfaces=[{"name": "home"}],
        ),
        identities.stores["work"],
        "work",
        f.url,
    )


async def test_locally_unavailable_group_stops_this_round_but_direct_recovers(
    fleet, identities, monkeypatch
):
    """Losing an optional grant must not terminate the local worker."""
    f = fleet
    lan = local_island(monkeypatch)
    mesh = _optional_group(f, identities)
    assert not mesh.discovery.pairs
    async with f.running("work", mesh) as task:
        stream = await f.dispatcher.open_agent("work", "echo")
        (agent,) = f.agents
        message = {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "session/prompt",
            "params": {"text": "once"},
        }
        await stream.send(message)
        await eventually(lambda: agent.received == [message])
        f.state.attempts.clear()
        f.state.block = True
        f.dispatcher.active["work"].connection.transport.abort()
        await eventually(lambda: f.row()["parked_streams"] == 1)
        agent.outgoing.put_nowait(note(4))
        await eventually(lambda: task.done() or len(f.state.attempts) >= 2, 10)
        if task.done():
            await task
            pytest.fail("the connector stopped before direct WSS returned")
        assert set(f.state.attempts) == {f.state.port}
        f.state.block = False
        await eventually(lambda: f.row()["connected"], 12)
        assert f.row()["route"]["via"] == []
        assert await asyncio.wait_for(stream.receive(), 4) == note(4)
        assert agent.received == [message] and f.agents == [agent]
        await stream.close()
    assert not lan.sent and not lan.servers and f.ports["entry"] not in f.state.attempts


async def test_remote_denial_still_stops_even_when_local_discovery_can_be_retried(net, monkeypatch):
    from acp_gateway.connectors import control, mesh_link_exchange
    from acp_gateway.connectors.mesh import LocalGroupInactive

    p = net
    client, relay = endpoints(p)
    attempts = []

    async def transport(url, *, dial=None, **kw):
        attempts.append(dial.path if dial else ())
        if dial is None:
            raise control._EndpointUnreachable("out")
        async with dial.socket():
            pytest.fail("a rejected link must not carry WSS credentials")

    async def attempt():
        await control._run_connection(p.url, mesh=client, hello=hello(p.client))

    monkeypatch.setattr(control, "_serve_connection", transport)
    async with relay.forwarding():
        allowed = relay._requests
        relay._requests = {}
        with pytest.raises(control.ConnectorAccessError, match="path or neighbor refused"):
            await attempt()
        assert attempts == [(), p.path]
        assert len(p.island.sent) == 1
        relay._requests = allowed

        # A local withdrawal after TLS authentication cannot be mistaken
        # for the remote refusal above, even with a valid response in flight.
        identify = client.contexts.identify

        def withdraw(*a, **kw):
            other = identify(*a, **kw)
            mesh_link_exchange.revoke(p.desk, "home", p.relay)
            return other

        with monkeypatch.context() as patch:
            context_type = type(client.contexts)
            original = context_type.identify
            patch.setattr(
                context_type,
                "identify",
                lambda obj, *a, **kw: (
                    withdraw(*a, **kw) if obj is client.contexts else original(obj, *a, **kw)
                ),
            )
            with pytest.raises(control.ConnectorUnavailable, match="local discovery disabled"):
                await attempt()
        assert attempts == [(), p.path] * 2 and len(p.island.sent) == 2
        with pytest.raises(LocalGroupInactive):
            async with client.socket(p.path):
                pytest.fail("local consent was withdrawn")
        assert not p.seen and len(p.island.sent) == 2


@pytest.mark.parametrize("event", ["inventory", "dial cleanup"])
async def test_loss_before_the_next_candidate_never_allows_the_second_path(
    fleet, identities, monkeypatch, event
):
    from types import SimpleNamespace

    from acp_gateway.connectors import control, mesh_lan

    f = fleet
    lan = local_island(monkeypatch)
    mesh = _optional_group(f, identities)
    live = [True]
    mesh.discovery.pairs["mini"] = SimpleNamespace(current=lambda: live[0])

    def withdraw(*a):
        live[0] = False
        return []

    monkeypatch.setattr(mesh_lan, "links", withdraw)
    attempts = []
    real = control._serve_connection

    async def transport(url, *, dial=None, **kw):
        attempts.append(dial.path if dial else ())
        if dial and event == "dial cleanup":
            dial.stack.callback(withdraw)
            raise control._EndpointUnreachable("out")
        return await real(url, dial=dial, **kw)

    f.state.block = True
    monkeypatch.setattr(control, "_serve_connection", transport)
    with pytest.raises(control.ConnectorUnavailable):
        await control._run_connection(
            f.url,
            mesh=mesh,
            hello=hello("work"),
            credential=f.credentials["work"],
            fingerprint=fingerprint(f.cert),
            local_factory=None,
        )
    assert attempts == [(), ("work", "mini")]
    assert not live[0] and not lan.sent and f.ports["entry"] not in f.state.attempts
