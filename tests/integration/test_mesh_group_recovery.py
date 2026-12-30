"""Two independently paired profiles, one WSS session and a synthetic local agent."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import mesh_link_exchange as links
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors.control import ConnectorAccessError, read_credential
from acp_gateway.connectors.mesh import MeshRefused
from acp_gateway.connectors.protocol import Hello
from acp_gateway.pairing import PairingService
from acp_gateway.storage import DB_FILENAME
from fakes.certs import fingerprint
from fakes.mesh import local_island, relay_ports
from integration.test_connector_resume import eventually, note
from integration.test_mesh_control import fleet as fleet
from integration.test_mesh_control import identities as identities
from integration.test_mesh_group_lan import configs, endpoints, source
from unit.test_mesh_link_exchange import complete, pin
from unit.test_mesh_membership import decide, full, invite, pair


@pytest.fixture
def mesh_registry_path(tmp_path):
    # The issuer verifies the same committed binding generations used by WSS.
    return tmp_path / "issuer" / DB_FILENAME


def enrolled(server, folder, f):
    folder.mkdir(mode=0o700)
    cfg = pair(server, folder)
    saved = folder / "setup.json"
    values = json.loads(saved.read_bytes())
    values["connection"].update(dispatcher_url=f.url, tls_fingerprint=fingerprint(f.cert))
    saved.write_text(json.dumps(values), encoding="utf-8")
    return load_config(cfg.config_path)


def configure(cfg, settings, *, relay=False):
    data = json.loads(cfg.config_path.read_bytes())
    if relay:
        data["agents"] = []
    data["connector"] = {"mesh": settings.model_dump(mode="json", exclude_none=True)}
    cfg.config_path.write_text(json.dumps(data), encoding="utf-8")
    return load_config(cfg.config_path)


async def test_two_paired_computers_agree_recover_move_rotate_and_lose_a_relay(
    fleet, tmp_path, monkeypatch
):
    f = fleet
    lan = local_island(monkeypatch)
    db = tmp_path / "issuer"
    service = PairingService(f.store, boundary=db / "pairing-boundary.json")
    server = service, service.bootstrap([])["owner_id"]
    a = enrolled(server, tmp_path / "desk", f)
    b = enrolled(server, tmp_path / "mini", f)
    ca, cb = groups.identity(a), groups.identity(b)
    worker = ca.device.computer
    relay = cb.device.computer
    path = worker, relay
    async with relay_ports(relay, island=lan, moves=("127.0.0.6",)) as ports:
        left, right = configs(path, ports[relay])
        right = right.model_copy(update={"relay_only": True})
        desk = configure(a, left)
        mini = configure(b, right, relay=True)
        p = SimpleNamespace(
            data=db,
            desk=desk,
            mini=mini,
            client=worker,
            relay=relay,
            url=f.url,
            left=left,
            right=right,
            x=ca.device,
            y=cb.device,
            participants=((ca, ("worker",)), (cb, ("relay",))),
            src=source(desk),
            dst=source(mini),
        )
        p.a, p.b = pin(p)
        for saved in (p.src, p.dst):
            assert saved.launch.tls_fingerprint == fingerprint(f.cert)
            f.credentials[saved.launch.computer_id] = read_credential(saved.launch.token_file)

        refused = invite(p)
        answer = decide(desk, refused)
        no = decide(mini, refused, False)
        with pytest.raises(ValueError, match="declined"):
            groups.finish(db, "home", (answer, no))
        with pytest.raises(ValueError):
            decide(mini, refused)
        assert not endpoints(p)[0].discovery.pairs and not lan.sent

        grant = full(p)
        for cfg in (desk, mini):
            with pytest.raises(ValueError):
                decide(cfg, grant.offer)
        proof = complete(p)
        client, via = endpoints(p)
        initial = client.discovery.require(relay)
        assert not lan.sent and not lan.servers
        hello = Hello(version=2, computer_id=relay, agents=[], role="relay")
        async with (
            f.running(relay, via, hello=hello, local_factory=None),
            f.running(worker, client),
        ):
            assert f.row(worker)["route"]["via"] == [] and not lan.sent
            stream = await f.dispatcher.open_agent(worker, "echo")
            (agent,) = f.agents
            request = {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "session/prompt",
                "params": {"text": "once"},
            }
            await stream.send(request)
            await eventually(lambda: agent.received == [request])
            f.state.block = True
            f.dispatcher.active[worker].connection.transport.abort()
            for step in (1, 2, 3):
                if step == 2:
                    lan.client = "127.0.0.5"
                    lan.responder = "127.0.0.6"
                if step == 3:
                    f.state.block = False
                    await asyncio.to_thread(links.revoke, mini, "home", worker)
                await eventually(lambda: f.row(worker)["parked_streams"] == 1, 8)
                agent.outgoing.put_nowait(note(step))
                expected = [] if step == 3 else [relay]
                await eventually(
                    lambda expected=expected: (
                        f.row(worker)["connected"] and f.row(worker)["route"]["via"] == expected
                    ),
                    12,
                )
                assert await asyncio.wait_for(stream.receive(), 4) == note(step)
            assert f.agents == [agent] and agent.received == [request]
            # Pin retrieval and WSS each authenticate a separate TCP connection.
            # Both need a fresh UDP exchange for each of the two fallback sessions.
            assert lan.sent == [ports[relay]] * 4
            assert not via.discovery.pairs[worker].current()
            assert f.row(worker)["active_streams"] == 1 and not f.row(worker)["parked_streams"]
            await stream.close()

        # The isolated client has not heard about the other end's withdrawal.
        assert initial.current()
        with pytest.raises(ValueError):
            links.apply(mini, "home", proof.final)
        full(p)
        complete(p)
        assert not initial.current()
        client, via = endpoints(p)
        assert client.discovery.require(relay).secret != initial.secret
        # The relay needs its own direct connection before it can advertise readiness.
        f.state.block = False
        async with f.running(relay, via, hello=hello, local_factory=None) as relay_task:
            f.state.block = True
            async with f.running(worker, client):
                assert f.row(worker)["route"]["via"] == [relay]
                f.state.block = False
                f.store.computers.revoke(relay)
                outcome = await asyncio.wait_for(
                    asyncio.gather(relay_task, return_exceptions=True), 8
                )
                assert isinstance(outcome[0], ConnectorAccessError)
                await eventually(
                    lambda: f.row(worker)["connected"] and f.row(worker)["route"]["via"] == [], 12
                )
                assert not via._admitting
        with pytest.raises(ValueError):
            groups.issuer_copy(db, "home")
        retired = groups.retire(db, "home")
        for cfg in (desk, mini):
            groups.apply(cfg, retired)
            with pytest.raises(ValueError):
                groups.apply(cfg, grant)
        before = len(lan.sent)
        with pytest.raises(MeshRefused):
            async with client.socket(path):
                pytest.fail("lost PC must not be used")
        assert len(lan.sent) == before and all(s.fileno() < 0 for s in lan.servers)
