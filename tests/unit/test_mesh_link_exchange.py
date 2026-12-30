"""Private journals for a pair of existing pins. All I/O is local and temporary."""

import shutil
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_lan_keys as manual
from acp_gateway.connectors import mesh_link as link
from acp_gateway.connectors import mesh_link_exchange as exchange
from acp_gateway.connectors import mesh_link_store as store
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.mesh_identity import MeshIdentity
from unit.test_mesh_membership import full
from unit.test_mesh_membership import lab as lab


def location(cfg):
    return cfg.settings.resolved_data_dir()


def database(data):
    return data / "groups" / "membership.db"


def query(data, sql):
    with closing(sqlite3.connect(database(data).as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def records(data):
    return query(data, "SELECT state,material FROM links")


def pin(lab):
    a = MeshIdentity(location(lab.desk))
    b = MeshIdentity(location(lab.mini))
    a.trust(lab.y.computer, b.public_path, b.current().fingerprint)
    b.trust(lab.x.computer, a.public_path, a.current().fingerprint)
    return a, b


@pytest.fixture
def pcs(lab):
    lab.a, lab.b = pin(lab)
    lab.grant = full(lab)
    lab.client = lab.x.computer
    lab.relay = lab.y.computer
    return lab


def complete(p):
    a = exchange.agree(p.desk, "home", p.relay, as_relay=False)
    b = exchange.agree(p.mini, "home", p.client, as_relay=True)
    box = exchange.seal(p.desk, "home", b)
    ticket = exchange.forward(p.data, "home", box)
    ack = exchange.receive(p.mini, "home", ticket)
    final = exchange.confirm(p.data, "home", ack)
    exchange.apply(p.desk, "home", final)
    exchange.apply(p.mini, "home", final)
    return SimpleNamespace(**locals())


def test_each_lost_answer_is_recovered_exactly_once_without_a_second_issuance(pcs):
    p = pcs
    before = query(p.data, "PRAGMA user_version")
    assert before == [(1,)]
    a = exchange.agree(p.desk, "home", p.relay, as_relay=False)
    assert exchange.member_copy(p.desk, "home", p.relay) == a
    with pytest.raises(ValueError):
        exchange.agree(p.desk, "home", p.relay, as_relay=False)
    b = exchange.agree(p.mini, "home", p.client, as_relay=True)
    assert exchange.member_copy(p.mini, "home", p.client) == b
    original = records(location(p.desk))[0][1]
    box = exchange.seal(p.desk, "home", b)
    with pytest.raises(ValueError):
        exchange.seal(p.desk, "home", b)
    assert exchange.member_copy(p.desk, "home", p.relay) == box
    assert exchange.status(p.desk, "home", p.relay)["state"] == "sent"
    assert records(location(p.desk))[0][1] != original
    ticket = exchange.forward(p.data, "home", box)
    assert exchange.issuer_copy(p.data, "home", p.client, p.relay) == ticket
    assert records(p.data) == [("forwarded", None)]
    with pytest.raises(ValueError):
        exchange.forward(p.data, "home", box)
    ack = exchange.receive(p.mini, "home", ticket)
    with pytest.raises(ValueError):
        exchange.receive(p.mini, "home", ticket)
    assert exchange.member_copy(p.mini, "home", p.client) == ack
    for cfg, peer, role in ((p.mini, p.client, True), (p.desk, p.relay, False)):
        with pytest.raises(ValueError):
            exchange.active_key(cfg, "home", peer, as_relay=role)
    final = exchange.confirm(p.data, "home", ack)
    assert exchange.issuer_copy(p.data, "home", p.client, p.relay) == final
    with pytest.raises(ValueError):
        exchange.confirm(p.data, "home", ack)
    for cfg, peer, role in ((p.mini, p.client, True), (p.desk, p.relay, False)):
        exchange.apply(cfg, "home", final)
        assert exchange.member_copy(cfg, "home", peer) == final
        assert exchange.status(cfg, "home", peer)["state"] == "ready"
        with pytest.raises(ValueError):
            exchange.apply(cfg, "home", final)
        with pytest.raises(ValueError):
            exchange.active_key(cfg, "home", peer, as_relay=not role)
    key = exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    assert key == exchange.active_key(p.mini, "home", p.client, as_relay=True)
    assert len(key) == 32 and key not in database(p.data).read_bytes()
    assert records(p.data) == [("confirmed", None)]
    assert key.hex() not in repr(exchange.status(p.desk, "home", p.relay))
    assert query(p.data, "PRAGMA user_version") == [(2,)]
    assert not list(p.a.root.glob("lan-*.key"))


def test_manual_pair_survives_withdrawal_and_new_revision_needs_fresh_consents(pcs):
    p = pcs
    manual.install(p.a, p.relay)
    previous = manual.load(p.a, p.relay)
    run = complete(p)
    old = exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    exchange.revoke(p.desk, "home", p.relay)
    assert records(location(p.desk)) == [("revoked", None)]
    assert exchange.status(p.desk, "home", p.relay)["state"] == "revoked"
    with pytest.raises(ValueError):
        exchange.agree(p.desk, "home", p.relay, as_relay=False)
    with pytest.raises(ValueError):
        exchange.apply(p.desk, "home", run.final)
    assert previous.current()
    assert groups.status(p.desk, "home")["state"] == "active"
    assert exchange.active_key(p.mini, "home", p.client, as_relay=True) == old
    full(p)
    for data in (p.data, location(p.desk), location(p.mini)):
        assert records(data) == []
    with pytest.raises(ValueError):
        exchange.forward(p.data, "home", run.box)
    complete(p)
    assert exchange.active_key(p.desk, "home", p.relay, as_relay=False) != old
    assert previous.current()


def test_no_pair_without_two_local_pins_and_the_relay_role(lab):
    p = lab
    full(p)
    with pytest.raises(ValueError):
        exchange.agree(p.desk, "home", p.y.computer, as_relay=False)
    a, _ = pin(p)
    for peer, role in ((p.y.computer, True), (p.x.computer, False), ("unknown", False)):
        with pytest.raises(ValueError):
            exchange.agree(p.desk, "home", peer, as_relay=role)
    exchange.agree(p.desk, "home", p.y.computer, as_relay=False)
    path = a._peer_path(p.y.computer)
    saved = path.read_bytes()
    path.unlink()
    with pytest.raises(ValueError):
        exchange.member_copy(p.desk, "home", p.y.computer)
    path.touch(mode=0o600)
    path.write_bytes(saved)
    with pytest.raises(ValueError):
        exchange.member_copy(p.desk, "home", p.y.computer)
    assert records(location(p.desk)) == [("revoked", None)]


def test_lost_pairing_at_dispatcher_fences_forwarded_and_future_delivery(pcs):
    p = pcs
    run = complete(p)
    p.store.computers.revoke(p.client)
    with pytest.raises(ValueError):
        exchange.issuer_copy(p.data, "home", p.client, p.relay)
    assert records(p.data) == []
    stop = groups.retire(p.data, "home")
    groups.apply(p.mini, stop)
    assert records(location(p.mini)) == []
    with pytest.raises(ValueError):
        exchange.apply(p.mini, "home", run.final)
    groups.leave(location(p.desk), "home")
    assert records(location(p.desk)) == []


def test_withdrawal_blocks_older_database_and_late_receipt(pcs):
    p = pcs
    run = complete(p)
    prev = p.base / "before"
    shutil.copyfile(database(location(p.desk)), prev)
    exchange.revoke(p.desk, "home", p.relay)
    with pytest.raises(ValueError):
        exchange.member_copy(p.desk, "home", p.relay)
    shutil.copyfile(prev, database(location(p.desk)))
    with pytest.raises(ValueError):
        exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    with pytest.raises(ValueError):
        exchange.apply(p.desk, "home", run.final)


@pytest.mark.parametrize("event", ["utc", "elapsed", "clock-reversed", "lost-credential"])
def test_endpoint_lease_ends_even_while_dispatcher_still_holds_confirmation(pcs, event):
    p = pcs
    run = complete(p)
    if event == "utc":
        p.clock[0] += 1800
    elif event == "elapsed":
        p.clock[1] += 1800 * offline_clock.NS
    elif event == "clock-reversed":
        p.clock[0] -= 1
    else:
        key = p.desk.config_path.parent / "computer.key"
        key.write_text("acpc_" + "A" * 43, encoding="ascii")
    with pytest.raises(ValueError):
        exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    assert records(location(p.desk)) == []
    with pytest.raises(ValueError):
        exchange.apply(p.desk, "home", run.final)
    if event != "clock-reversed":
        assert exchange.issuer_copy(p.data, "home", p.client, p.relay) == run.final


def test_slot_cap_and_bad_documents_cannot_replace_the_current_round(pcs, monkeypatch):
    p = pcs
    exchange.agree(p.desk, "home", p.relay, as_relay=False)
    b = exchange.agree(p.mini, "home", p.client, as_relay=True)
    wrong = b.model_copy(update={"signature": "f" * 128})
    with pytest.raises(ValueError):
        exchange.seal(p.desk, "home", wrong)
    box = exchange.seal(p.desk, "home", b)
    assert g.decode(g.encode(box), link.Envelope) == box
    monkeypatch.setattr(store, "MAX_LINKS", 0)
    with pytest.raises(ValueError, match="limit"):
        exchange.forward(p.data, "home", box)
    assert groups.issuer_copy(p.data, "home") == p.grant
    monkeypatch.setattr(store, "MAX_LINKS", 1)
    ticket = exchange.forward(p.data, "home", box)
    assert exchange.issuer_copy(p.data, "home", p.client, p.relay) == ticket


@pytest.mark.parametrize("removed", ["peer", "local"])
def test_disappearing_pin_or_credential_blocks_even_an_already_checked_key(
    pcs, monkeypatch, removed
):
    p = pcs
    complete(p)
    path = (
        p.a._peer_path(p.relay) if removed == "peer" else p.desk.config_path.parent / "computer.key"
    )
    saved = path.read_bytes()
    original = store.unpack

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        path.unlink()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "unpack", changed)
        with pytest.raises(ValueError):
            exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    assert not path.exists()
    path.touch(mode=0o600)
    path.write_bytes(saved)
    with pytest.raises(ValueError):
        exchange.active_key(p.desk, "home", p.relay, as_relay=False)
    assert all(material is None for state, material in records(location(p.desk)))


def test_one_initial_clock_record_and_one_decision_commit_per_agreement(pcs, monkeypatch):
    from acp_gateway.connectors import offline_storage

    p = pcs
    original = offline_storage._write_witness
    writes = []

    def record(*args):
        writes.append(1)
        return original(*args)

    def advance():
        p.clock[1] += 100
        return p.clock[1]

    monkeypatch.setattr(offline_storage, "_write_witness", record)
    monkeypatch.setattr(offline_clock, "tick", advance)
    exchange.agree(p.desk, "home", p.relay, as_relay=False)
    assert len(writes) == 2


def test_final_sync_overruns_lease_without_yielding_a_packet(pcs, monkeypatch):
    from acp_gateway.connectors import offline_storage

    p = pcs
    original = offline_storage._write_witness

    def late(*args):
        original(*args)
        p.clock[1] += 1800 * offline_clock.NS

    with monkeypatch.context() as patch:
        patch.setattr(offline_storage, "_write_witness", late)
        with pytest.raises(ValueError):
            exchange.agree(p.desk, "home", p.relay, as_relay=False)
    assert groups.status(p.desk, "home")["state"] == "expired"
    assert records(location(p.desk)) == []
