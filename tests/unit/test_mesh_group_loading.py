"""Startup scales with groups without granting a group-wide discovery secret."""

from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from acp_gateway.connectors import mesh_identity as tls
from acp_gateway.connectors import mesh_link_exchange as links
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors import offline_storage as storage
from acp_gateway.connectors.control import read_credential
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.mesh import MeshNetwork
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_group_lan import Source
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Store
from unit.test_mesh_link_exchange import complete
from unit.test_mesh_link_exchange import pcs as pcs
from unit.test_mesh_membership import lab as lab
from unit.test_mesh_membership import pair


def _approved(root, registry):
    service = PairingService(registry, boundary=root / "issuer" / "pairing-boundary.json")
    owner = service.bootstrap([])["owner_id"]
    devices = []
    for i in range(4):
        folder = root / str(i)
        folder.mkdir(mode=0o700)
        devices.append(pair((service, owner), folder))
    records = [groups.identity(cfg) for cfg in devices]
    participants = [(reg, ("relay",) if i else ("worker",)) for i, reg in enumerate(records)]
    offer = groups.invite(root / "issuer", "home", participants)
    votes = [groups.decide(cfg, offer, offer.code, approve=True) for cfg in devices]
    grant = groups.finish(root / "issuer", "home", votes)
    for cfg in devices:
        groups.apply(cfg, grant)
    desk = devices[0]
    client = records[0].device.computer
    cert = tls.MeshIdentity(desk.settings.resolved_data_dir())
    peers = []
    for cfg, reg in zip(devices[1:], records[1:], strict=True):
        peer = reg.device.computer
        other = tls.MeshIdentity(cfg.settings.resolved_data_dir())
        cert.trust(peer, other.public_path, reg.device.tls)
        other.trust(client, cert.public_path, records[0].device.tls)
        complete(
            SimpleNamespace(data=root / "issuer", desk=desk, mini=cfg, client=client, relay=peer)
        )
        peers.append(peer)
    return desk, cert, peers


def _start(desk, cert, peers, *, override=None):
    launch = ConnectorLaunch.from_saved(desk)
    source = Source.bind(desk, launch, read_credential(launch.token_file))
    names = {peer: "home" for peer in peers}
    if override:
        names.update(override)
    mesh = MeshSettings(
        paths=[(launch.computer_id, p) for p in peers],
        peers={p: dict(discovery="group", group=names[p]) for p in peers},
        lan_interfaces=[dict(name="offline")],
    )
    return MeshNetwork(mesh, cert, launch.computer_id, launch.dispatcher_url, group_source=source)


def test_one_verified_roster_for_three_independent_links(tmp_path, monkeypatch):
    (tmp_path / "issuer").mkdir(mode=0o700)
    with closing(Store.open_in(tmp_path / "issuer")) as registry:
        desk, cert, peers = _approved(tmp_path, registry)
        with (
            patch.object(storage, "_write_witness", wraps=storage._write_witness) as write,
            patch.object(tls, "_private", wraps=tls._private) as checks,
            patch.object(storage, "_open_store", wraps=storage._open_store) as opened,
        ):
            mesh = _start(desk, cert, peers)
            keys = {p: mesh.discovery.require(p).secret for p in peers}
            assert len(set(keys.values())) == len(peers)
            assert opened.call_count == 1
            assert write.call_count <= 2
            assert checks.call_count <= 5

        a, b, c = peers
        missing = _start(desk, cert, peers, override={a: "elsewhere"})
        assert set(missing.discovery.pairs) == {b, c}
        assert mesh.discovery.require(a).current()
        links.revoke(desk, "home", b)
        with pytest.raises(ValueError):
            mesh.discovery.require(b)
        for peer in (a, c):
            assert mesh.discovery.require(peer).secret == keys[peer]
        # A pin disappears after loading the TLS contexts. A different
        # peer's pair remains usable. Restoring the file cannot undo the loss.
        original = cert.contexts
        path = cert._peer_path(a)
        moved = path.with_suffix(".missing")

        def lost(*args, **kwargs):
            ctx = original(*args, **kwargs)
            path.rename(moved)
            return ctx

        with monkeypatch.context() as change:
            change.setattr(cert, "contexts", lost)
            partial = _start(desk, cert, peers)
            assert set(partial.discovery.pairs) == {c}
        moved.rename(path)
        restored = _start(desk, cert, peers)
        assert set(restored.discovery.pairs) == {c}
        assert restored.discovery.require(c).secret == keys[c]
        assert links.status(desk, "home", a)["state"] == "revoked"
        assert links.status(desk, "home", b)["state"] == "revoked"
        assert groups.status(desk, "home")["state"] == "active"


@pytest.mark.parametrize("stage", ["agreed", "sent", "received", "opposite"])
def test_observed_pin_replacement_stops_pending_or_opposite_agreement(pcs, stage):
    p = pcs
    if stage == "opposite":
        complete(p)
    else:
        links.agree(p.desk, "home", p.relay, as_relay=False)
        if stage != "agreed":
            consent = links.agree(p.mini, "home", p.client, as_relay=True)
            sent = links.seal(p.desk, "home", consent)
            if stage == "received":
                ticket = links.forward(p.data, "home", sent)
                links.receive(p.mini, "home", ticket)
    if stage in ("received", "opposite"):
        cfg, cert, peer = p.mini, p.b, p.client
    else:
        cfg, cert, peer = p.desk, p.a, p.relay
    assert links.status(cfg, "home", peer)["state"] == ("ready" if stage == "opposite" else stage)
    path = cert._peer_path(peer)
    saved = path.read_bytes()
    # A structurally valid new certificate for the same computer ID.
    path.write_bytes(tls._issue(peer)[0])
    assert not _start(cfg, cert, [peer]).discovery.pairs
    path.write_bytes(saved)
    assert links.status(cfg, "home", peer)["state"] == "revoked"
    with pytest.raises(ValueError):
        links.member_copy(cfg, "home", peer)
