"""Two consented relay PCs, one worker and one running agent on loopback."""

import asyncio
import json
from types import SimpleNamespace

import pytest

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
    return bind(f, configure(cfg, settings, relay=relay))


def bind(f, cfg):
    settings = cfg.settings.connector.mesh
    consent = source(cfg)
    node = consent.launch.computer_id
    f.credentials[node] = read_credential(consent.launch.token_file)
    identity = MeshIdentity(cfg.settings.resolved_data_dir())
    return MeshNetwork(settings, identity, node, f.url, group_source=consent)


@pytest.fixture
async def adaptive_group(fleet, tmp_path, monkeypatch, capsys):
    from time import monotonic, time

    from acp_gateway.connectors import mesh_group_store

    # These tests vary reachability, not the host's wall clock. Advance
    # group UTC with elapsed time across the three temporary profiles.
    # Rollback and expiry are injected separately in test_mesh_group_lan.
    epoch, origin = time(), monotonic()
    monkeypatch.setattr(mesh_group_store, "now", lambda: int(epoch + (monotonic() - origin)))
    f = fleet
    lan = local_island(monkeypatch)
    snapshots = []

    def segment():
        snapshots.append(lan.client)
        return lan.client

    monkeypatch.setattr(mesh_adaptive, "local_scope", segment)
    pcs, (worker, first, second) = enroll_three(f, tmp_path)
    async with relay_ports(first, second, island=lan, moves=("127.0.0.6",)) as ports:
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

        async with running(first, a), running(second, b):
            yield SimpleNamespace(
                worker=worker,
                client=client,
                first=first,
                second=second,
                a=a,
                b=b,
                config_path=pcs[0].config_path,
                lan=lan,
                snapshots=snapshots,
                ports=ports,
                paths=paths,
            )
        assert not a._active and not b._active
    assert all(server.fileno() == -1 for server in lan.servers)


async def test_two_owned_neighbors_change_without_rewriting_the_path_or_replaying_a_turn(
    fleet, adaptive_group
):
    f, g = fleet, adaptive_group
    worker, first, second = g.worker, g.first, g.second
    client, a, lan = g.client, g.a, g.lan
    snapshots, ports, paths = g.snapshots, g.ports, g.paths
    async with f.running(worker, client):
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


async def test_cancel_parked_on_the_dispatcher_crosses_a_new_preferred_neighbor_only_once(
    fleet, adaptive_group
):
    """Cancel is a notification on the original stream, even after another outage."""
    g = adaptive_group
    f = fleet
    request = {
        "jsonrpc": "2.0",
        "id": 8,
        "method": "session/prompt",
        "params": {"sessionId": "active", "prompt": []},
    }
    cancel = {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "active"}}
    reply = {"jsonrpc": "2.0", "id": 8, "result": {"stopReason": "cancelled"}}
    f.state.block = True
    g.a._admitting = False
    async with f.running(g.worker, g.client):
        stream = await f.dispatcher.open_agent(g.worker, "echo")
        (agent,) = f.agents
        await stream.send(request)
        await eventually(lambda: agent.received == [request])
        # Two rounds train B without issuing a second prompt.
        f.dispatcher.active[g.worker].connection.transport.abort()
        await eventually(lambda: f.row(g.worker)["parked_streams"] == 1, 8)
        await eventually(lambda: f.row(g.worker)["active_streams"] == 1, 12)
        assert f.row(g.worker)["route"]["via"] == [g.second]
        g.a._admitting = True
        g.lan.sent.clear()
        f.dispatcher.active[g.worker].connection.transport.abort()
        await eventually(lambda: f.row(g.worker)["parked_streams"] == 1, 8)
        await stream.send(cancel)
        assert agent.received == [request]
        await eventually(lambda: agent.received == [request, cancel], 12)
        assert f.row(g.worker)["route"]["order_reason"] == "available"
        assert g.lan.sent == [g.ports[g.second]] * 2
        agent.outgoing.put_nowait(reply)
        assert await asyncio.wait_for(stream.receive(), 4) == reply
        # A later reconnect must retire both the response and the cancellation.
        f.state.block = False
        f.dispatcher.active[g.worker].connection.transport.abort()
        await eventually(lambda: f.row(g.worker)["parked_streams"] == 1, 8)
        await eventually(lambda: f.row(g.worker)["active_streams"] == 1, 12)
        assert f.row(g.worker)["route"]["via"] == []
        agent.outgoing.put_nowait(note(4))
        assert await asyncio.wait_for(stream.receive(), 4) == note(4)
        assert agent.received == [request, cancel] and f.agents == [agent]
        await stream.close()
        await eventually(agent.closed.is_set)


async def test_lost_receipt_can_take_the_other_permitted_path_without_reading_again(
    fleet, adaptive_group, monkeypatch
):
    """The first relay disappears after durable storage but before the PC sees the receipt."""
    from acp_gateway.config import load_config
    from acp_gateway.connectors import offline, offline_upload
    from acp_gateway.connectors.launch import ConnectorLaunch
    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.offline_publication import delivery
    from acp_gateway.connectors.protocol import OfflineAck
    from acp_gateway.connectors.relay import RelayPeer
    from fakes.offline import SAMPLE, report

    f, g = fleet, adaptive_group
    f.dispatcher.offline_reports = f.store.offline_reports
    config_path = g.config_path
    settings = json.loads(config_path.read_bytes())
    settings["connector"]["publish_offline_results"] = True
    config_path.write_text(json.dumps(settings), encoding="utf-8")
    cfg = load_config(config_path)
    # Enabling publication changes the launch settings. Bind the new profile.
    client = bind(f, cfg)
    launch = ConnectorLaunch.from_saved(cfg)
    offline.execute(cfg, "enable")
    report(config_path.parent)
    key = offline.execute(cfg, "prepare")["task_id"]
    assert offline.execute(cfg, "run", task_id=key)["result"] == SAMPLE
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("re-read the source"))
    clock = [offline.now()]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    delivery(cfg, "publish", key)
    publisher = offline_upload.OfflinePublisher(
        cfg, launch, f.credentials[g.worker], ConnectorMaintenance([], {})
    )
    receipts = []
    sent = RelayPeer.send

    async def lose_first(self, frame):
        if isinstance(frame, OfflineAck):
            receipts.append((frame, f.row(g.worker)["route"]["via"]))
            if len(receipts) == 1:
                g.a._admitting = False
                clock[0] += 20
                self.connection.transport.abort()
                return
        await sent(self, frame)

    monkeypatch.setattr(RelayPeer, "send", lose_first)
    f.state.block = True
    received = asyncio.Event()
    loop = asyncio.get_running_loop()
    record = offline_upload.acknowledge

    def acknowledge(*args):
        ok = record(*args)
        if ok:
            loop.call_soon_threadsafe(received.set)
        return ok

    monkeypatch.setattr(offline_upload, "acknowledge", acknowledge)
    async with f.running(g.worker, client, hello=launch.hello(cfg), offline_publisher=publisher):
        await asyncio.wait_for(received.wait(), 30)
        assert delivery(cfg, "delivery", key)["delivery"] == "delivered"
        (old, route), (new, retry) = receipts
        assert route == [g.first] and retry == [g.second]
        assert old.task_id == new.task_id == key and old.status == new.status == "stored"
        assert old.epoch != new.epoch and old.request != new.request
        (stored,) = f.store.offline_reports.recent(g.worker)
        assert stored["result"] == SAMPLE and not f.agents
        for neighbor in (g.first, g.second):
            assert not f.store.offline_reports.recent(neighbor)
        assert g.lan.sent == [g.ports[g.first]] * 4 + [g.ports[g.second]] * 2
