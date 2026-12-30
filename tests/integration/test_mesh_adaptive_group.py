"""Two consented relay PCs, one worker and one running agent on loopback."""

import asyncio
from types import SimpleNamespace

from acp_gateway.cli.main import main
from acp_gateway.connectors import mesh_adaptive
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors.control import read_credential
from acp_gateway.connectors.mesh import MeshNetwork
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.connectors.protocol import Hello
from acp_gateway.pairing import PairingService
from fakes.mesh import local_island, relay_ports
from integration.test_connector_resume import eventually, note
from integration.test_mesh_control import fleet as fleet
from integration.test_mesh_control import identities as identities
from integration.test_mesh_group_lan import configs, source
from integration.test_mesh_group_recovery import configure, enrolled
from integration.test_mesh_group_recovery import mesh_registry_path as mesh_registry_path
from unit.test_mesh_link_exchange import complete, pin


def enroll_three(f, tmp_path):
    db = tmp_path / "issuer"
    service = PairingService(f.store, boundary=db / "pairing-boundary.json")
    server = service, service.bootstrap([])["owner_id"]
    pcs = [enrolled(server, tmp_path / name, f) for name in ("desk", "first", "second")]
    who = [groups.identity(cfg) for cfg in pcs]
    worker, first, second = (a.device.computer for a in who)
    offer = groups.invite(
        db, "home", [(who[0], ("worker",)), (who[1], ("relay",)), (who[2], ("relay",))]
    )
    votes = [groups.decide(cfg, offer, offer.code, approve=True) for cfg in pcs]
    grant = groups.finish(db, "home", votes)
    for cfg in pcs:
        groups.apply(cfg, grant)
    for cfg, member in zip(pcs[1:], who[1:], strict=True):
        p = SimpleNamespace(
            data=db,
            desk=pcs[0],
            mini=cfg,
            client=worker,
            relay=member.device.computer,
            x=who[0].device,
            y=member.device,
        )
        pin(p)
        complete(p)
    return pcs, (worker, first, second)


def network(f, cfg, settings, *, relay):
    cfg = configure(cfg, settings, relay=relay)
    consent = source(cfg)
    node = consent.launch.computer_id
    f.credentials[node] = read_credential(consent.launch.token_file)
    identity = MeshIdentity(cfg.settings.resolved_data_dir())
    return MeshNetwork(settings, identity, node, f.url, group_source=consent)


async def test_two_owned_neighbors_change_without_rewriting_the_path_or_replaying_a_turn(
    fleet, tmp_path, monkeypatch, capsys
):
    f = fleet
    lan = local_island(monkeypatch)
    snapshots = []

    def segment():
        snapshots.append(lan.client)
        return lan.client

    monkeypatch.setattr(mesh_adaptive, "local_scope", segment)
    pcs, (worker, first, second) = enroll_three(f, tmp_path)
    async with relay_ports(first, second) as ports:
        paths = [(worker, first), (worker, second)]
        settings = MeshSettings(
            route_selection="adaptive",
            paths=paths,
            lan_interfaces=[{"name": "home"}],
            peers={
                node: {"discovery": "group", "group": "home", "port": ports[node]}
                for node in (first, second)
            },
        )
        client = network(f, pcs[0], settings, relay=False)
        relays = []
        for path, cfg in zip(paths, pcs[1:], strict=True):
            right = configs(path, ports[path[1]])[1].model_copy(update={"relay_only": True})
            relays.append(network(f, cfg, right, relay=True))
        a, b = relays
        assert main(["--config", str(pcs[0].config_path), "mesh", "check"]) == 0
        printed = capsys.readouterr()
        assert "Adaptive order" in printed.out and "Passive only" in printed.out
        for number, node in enumerate((first, second), 1):
            assert f"[{number}] Fallback {worker} -> {node} · cost 0" in printed.out
        assert "acpc_" not in printed.out + printed.err
        assert not lan.sent and not lan.servers and not snapshots

        def running(node, via):
            hello = Hello(version=2, computer_id=node, agents=[], role="relay")
            return f.running(node, via, hello=hello, local_factory=None)

        async with running(first, a), running(second, b), f.running(worker, client):
            stream = await f.dispatcher.open_agent(worker, "echo")
            (agent,) = f.agents
            request = {
                "jsonrpc": "2.0",
                "id": 43,
                "method": "session/prompt",
                "params": {"text": "single delivery"},
            }
            await stream.send(request)
            await eventually(lambda: agent.received == [request])
            assert not lan.sent and not snapshots
            f.state.block = True
            a._admitting = False

            async def recover(step, node, expected, *, move=False):
                lan.sent.clear()
                if move:
                    lan.client = "127.0.0.5"
                    lan.responder = "127.0.0.6"
                else:
                    f.dispatcher.active[worker].connection.transport.abort()
                await eventually(lambda: f.row(worker)["parked_streams"] == 1, 8)
                agent.outgoing.put_nowait(note(step))
                await eventually(
                    lambda: (
                        f.row(worker)["connected"]
                        and f.row(worker)["route"]["via"] == ([node] if node else [])
                    ),
                    12,
                )
                assert await asyncio.wait_for(stream.receive(), 4) == note(step)
                assert lan.sent == [ports[peer] for peer in expected]
                assert agent.received == [request] and f.agents == [agent]

            # The first relay is unavailable for two independent rounds.
            # Each healthy fallback uses one contact for pinning and one for WSS.
            for step in (1, 2):
                await recover(step, second, [first, first, second, second])
                assert f.row(worker)["route"]["unavailable"] == 2
            a._admitting = True
            # The working stream stays on the second relay. After the next
            # interruption the two fresh outcomes save both unsuccessful queries.
            assert f.row(worker)["route"]["via"] == [second]
            await recover(3, second, [second, second])
            assert f.row(worker)["route"]["order_reason"] == "available"
            assert f.row(worker)["route"]["unavailable"] == 1
            await recover(4, first, [first, first], move=True)
            assert f.row(worker)["route"]["order_reason"] == "pending"
            f.state.block = False
            await recover(5, None, [])
            assert snapshots == ["127.0.0.2"] * 3 + ["127.0.0.5"]
            assert client.routes == tuple(paths) and client.history.samples(client) == []
            await stream.close()
        assert not a._active and not b._active
    assert all(server.fileno() == -1 for server in lan.servers)
