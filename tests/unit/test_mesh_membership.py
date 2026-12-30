"""A real paired local registry plus independent device stores. No listeners."""

import secrets
import shutil
import socket
from contextlib import closing
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_group_store as records
from acp_gateway.connectors import mesh_membership as groups
from acp_gateway.connectors import offline, offline_clock, offline_storage
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Store
from fakes.offline import enrolled

NOW = 1_798_000_000


def pair(server, parent, target=None):
    service, owner = server
    token = secrets.token_urlsafe(32)
    req = service.request(owner, token, "Lab", target=target)
    service.decide("local", req["request_id"], req["verification"], approve=True)
    identity = service.claim(req["request_id"], token)
    service.ack(req["request_id"], token, identity["credential"])
    name = identity["computer_id"]
    cfg = enrolled(parent, computer=name)
    (parent / "computer.key").write_text(identity["credential"], encoding="ascii")
    MeshIdentity(cfg.settings.resolved_data_dir()).initialize(name)
    return cfg


@pytest.fixture
def lab(tmp_path, monkeypatch):
    def blocked(*a, **k):
        pytest.fail("membership must not contact any network")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "sendto", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    clock = [NOW, 10**12]
    monkeypatch.setattr(records, "now", lambda: clock[0])
    monkeypatch.setattr(offline_clock, "tick", lambda: clock[1])
    data = tmp_path / "dispatcher"
    data.mkdir(mode=0o700)
    with closing(Store.open_in(data)) as store:
        p = PairingService(store, boundary=data / "pairing-boundary.json")
        owner = p.bootstrap([])["owner_id"]
        a, b = tmp_path / "desk", tmp_path / "mini"
        for path in (a, b):
            path.mkdir(mode=0o700)
        desk = pair((p, owner), a)
        mini = pair((p, owner), b)
        x, y = groups.identity(desk), groups.identity(mini)
        participants = ((x, ("worker",)), (y, ("controller", "relay")))
        yield SimpleNamespace(
            data=data,
            store=store,
            pairing=p,
            owner=owner,
            desk=desk,
            mini=mini,
            x=x.device,
            y=y.device,
            participants=participants,
            clock=clock,
            base=tmp_path,
        )


def invite(lab, *, ttl=3600, name="home"):
    return groups.invite(lab.data, name, lab.participants, ttl=ttl)


def decide(cfg, offer, approve=True, **kw):
    return groups.decide(cfg, offer, offer.code, approve=approve, **kw)


def full(lab, *, ttl=3600, cap=1800):
    offer = invite(lab, ttl=ttl)
    a = decide(lab.desk, offer, cap=cap)
    b = decide(lab.mini, offer)
    grant = groups.finish(lab.data, "home", (a, b))
    groups.apply(lab.desk, grant)
    groups.apply(lab.mini, grant)
    return grant


def test_new_pairing_requires_two_votes_and_recovery_only_exports_old_decision(lab):
    assert not (lab.data / "groups").exists()
    assert not (lab.desk.settings.resolved_data_dir() / "offline").exists()
    assert groups.identity(lab.desk).device == lab.x
    offer = invite(lab)
    assert groups.issuer_copy(lab.data, "home") == offer
    with pytest.raises(ValueError, match="comparison"):
        groups.decide(lab.desk, offer, "0" * 64, approve=True)
    a = decide(lab.desk, offer)
    with pytest.raises(ValueError):
        decide(lab.desk, offer)
    assert groups.member_copy(lab.desk, "home") == a
    with pytest.raises(ValueError):
        groups.finish(lab.data, "home", (a,))
    assert groups.status(lab.desk, "home")["state"] == "approved"
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    b = decide(lab.mini, offer)
    grant = groups.finish(lab.data, "home", (a, b))
    with pytest.raises(ValueError):
        groups.finish(lab.data, "home", (a, b))
    assert groups.issuer_copy(lab.data, "home") == grant
    groups.apply(lab.desk, grant)
    groups.apply(lab.mini, grant)
    assert groups.status(lab.desk, "home")["state"] == "active"
    assert groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    assert groups.eligible(lab.mini, "home", lab.x.computer, "request")
    assert not groups.eligible(lab.mini, "home", lab.x.computer, "view")
    assert not groups.eligible(lab.mini, "home", lab.x.computer, "issue")
    assert not groups.eligible(lab.mini, "home", "elsewhere", "request")
    with pytest.raises(ValueError):
        groups.apply(lab.desk, grant)
    assert not (lab.desk.settings.resolved_data_dir() / "offline").exists()
    assert lab.store.schema_version == 18


def test_no_forged_vote_or_cross_group_and_a_refusal_is_final(lab):
    home = invite(lab)
    a = decide(lab.desk, home)
    other = invite(lab, name="guest")
    foreign = decide(lab.mini, other)
    with pytest.raises(ValueError):
        groups.finish(lab.data, "home", (a, foreign))
    b = decide(lab.mini, home, False)
    with pytest.raises(ValueError):
        groups.finish(lab.data, "home", (a, b))
    assert groups.member_copy(lab.mini, "home") == b
    assert groups.status(lab.mini, "home")["state"] == "declined"
    with pytest.raises(ValueError):
        decide(lab.mini, home)
    with pytest.raises(ValueError):
        groups.finish(lab.data, "home", (a, b))


def test_two_versions_rejoin_retirement_leaving_and_manual_pair_independence(lab):
    from acp_gateway.connectors import mesh_lan_keys as lan

    left, right = [MeshIdentity(cfg.settings.resolved_data_dir()) for cfg in (lab.desk, lab.mini)]
    left.trust(lab.y.computer, right.public_path, right.current().fingerprint)
    lan.install(left, lab.y.computer)
    manual = lan.load(left, lab.y.computer)
    first = full(lab)
    removal = groups.retire(lab.data, "home")
    assert removal.body.revision == 2 and groups.issuer_copy(lab.data, "home") == removal
    groups.apply(lab.desk, removal)
    assert groups.status(lab.desk, "home")["state"] == "retired"
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    assert groups.status(lab.mini, "home")["state"] == "active"
    for old in (first, removal):
        with pytest.raises(ValueError):
            groups.apply(lab.desk, old)
    with pytest.raises(ValueError):
        decide(lab.desk, first.offer)
    newer = full(lab)
    assert newer.body.revision == 3
    with pytest.raises(ValueError):
        groups.apply(lab.mini, removal)
    assert groups.status(lab.mini, "home")["state"] == "active"
    groups.leave(lab.mini.settings.resolved_data_dir(), "home")
    assert groups.status(lab.mini, "home")["state"] == "left"
    with pytest.raises(ValueError):
        groups.apply(lab.mini, newer)
    assert manual.current()


def test_only_acknowledged_same_owner_current_enrollment_can_finalize_or_recover(lab):
    offer = invite(lab)
    votes = decide(lab.desk, offer), decide(lab.mini, offer)
    lab.store.computers.issue(lab.x.computer, lab.base / "rotated.key")
    with pytest.raises(ValueError, match="binding"):
        groups.finish(lab.data, "home", votes)
    with pytest.raises(ValueError):
        invite(lab)
    with pytest.raises(ValueError):
        groups.issuer_copy(lab.data, "home")
    # Revocation never requires the lost PC to remain available.
    removal = groups.retire(lab.data, "home")
    groups.apply(lab.mini, removal)
    assert groups.status(lab.mini, "home")["state"] == "retired"


def test_changes_outside_the_owner_fail_closed(lab):
    lab.store._conn.execute(
        "UPDATE pairing_bindings SET owner_id=? WHERE computer_id=?",
        ("owner_" + "f" * 32, lab.x.computer),
    )
    with pytest.raises(ValueError):
        invite(lab)
    assert not (lab.data / "groups").exists()


@pytest.mark.parametrize("reason", ["leave", "key", "tls"])
def test_local_identity_changes_close_old_membership_even_after_restore(lab, reason):
    grant = full(lab)
    mesh = MeshIdentity(lab.desk.settings.resolved_data_dir())
    if reason == "leave":
        groups.leave(lab.desk.settings.resolved_data_dir(), "home")
    else:
        edited = (
            lab.desk.config_path.parent / "computer.key" if reason == "key" else mesh.public_path
        )
        old = edited.read_bytes()
        if reason == "key":
            edited.write_text("acpc_" + secrets.token_urlsafe(32), encoding="ascii")
        else:
            changed = MeshIdentity(lab.base / "other")
            edited.write_bytes(changed.initialize(lab.x.computer).pem)
        with pytest.raises(ValueError):
            groups.member_copy(lab.desk, "home")
        edited.write_bytes(old)
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    with pytest.raises(ValueError):
        groups.apply(lab.desk, grant)


@pytest.mark.parametrize("event", ["wall", "elapsed", "rollback", "reset", "missing"])
def test_no_outcome_returns_after_a_limit_or_observed_clock_problem(lab, event, monkeypatch):
    grant = full(lab, cap=60)
    before = list(lab.clock)
    if event == "wall":
        lab.clock[0] += 60
    elif event == "elapsed":
        lab.clock[1] += 60 * offline_clock.NS
    elif event == "rollback":
        lab.clock[0] -= 2
    elif event == "reset":
        lab.clock[1] -= 1
    else:

        def missing():
            raise ValueError("clock missing")

        monkeypatch.setattr(offline_clock, "tick", missing)
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    lab.clock[:] = before
    monkeypatch.setattr(offline_clock, "tick", lambda: lab.clock[1])
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    with pytest.raises(ValueError):
        groups.apply(lab.desk, grant)


def test_duration_limited_by_response_and_not_extended_by_delayed_application(lab):
    offer = invite(lab)
    a, b = decide(lab.desk, offer, cap=61), decide(lab.mini, offer)
    grant = groups.finish(lab.data, "home", (a, b))
    lab.clock[1] += 60 * offline_clock.NS
    groups.apply(lab.desk, grant)
    assert groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    lab.clock[1] += offline_clock.NS
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    lab.clock[1] += 539 * offline_clock.NS
    with pytest.raises(ValueError):
        groups.apply(lab.mini, grant)


def test_rollback_of_database_and_file_leases_cannot_restore_revoked_grant(lab):
    grant = full(lab)
    root = lab.mini.settings.resolved_data_dir()
    db = root / "groups" / "membership.db"
    previous = lab.base / "old.db"
    shutil.copyfile(db, previous)
    with records.open_groups(root), pytest.raises(ValueError):
        groups.leave(root, "home")
    groups.leave(root, "home")
    shutil.copyfile(previous, db)
    with pytest.raises(ValueError, match="marker"):
        groups.status(lab.mini, "home")
    assert not groups.eligible(lab.mini, "home", lab.x.computer, "request")
    with pytest.raises(ValueError):
        groups.apply(lab.mini, grant)


def test_interrupted_revocation_is_durable_and_isolated_from_offline_tasks(lab, monkeypatch):
    offline.execute(lab.desk, "enable", ttl=300)
    task = offline.execute(lab.desk, "prepare")
    grant = full(lab)
    root = lab.desk.settings.resolved_data_dir()

    def power_cut(*a):
        raise OSError("power loss")

    with monkeypatch.context() as m:
        m.setattr(offline_storage, "_write_witness", power_cut)
        with pytest.raises(ValueError):
            groups.leave(root, "home")
    assert groups.status(lab.desk, "home")["state"] == "left"
    with pytest.raises(ValueError):
        groups.apply(lab.desk, grant)
    assert offline.execute(lab.desk, "show", task_id=task["task_id"])["state"] == "prepared"


def test_a_clock_change_during_slow_credential_checks_cannot_admit_work(lab, monkeypatch):
    full(lab, cap=4)
    real = groups.read_credential

    def slow(path):
        lab.clock[1] += 5 * offline_clock.NS
        return real(path)

    monkeypatch.setattr(groups, "read_credential", slow)
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")
    assert groups.status(lab.desk, "home")["state"] == "expired"


def test_confirmation_window_can_end_while_reading_local_identity(lab, monkeypatch):
    offer = invite(lab)
    real = groups.read_credential

    def later(path):
        lab.clock[0] += 600
        lab.clock[1] += 600 * offline_clock.NS
        return real(path)

    monkeypatch.setattr(groups, "read_credential", later)
    with pytest.raises(ValueError):
        decide(lab.mini, offer)


def test_lost_device_invalidates_export_but_not_retirement(lab):
    full(lab)
    lab.store.computers.revoke(lab.x.computer)
    with pytest.raises(ValueError, match="binding"):
        groups.issuer_copy(lab.data, "home")
    removed = groups.retire(lab.data, "home")
    assert groups.retire(lab.data, "home") == removed
    groups.apply(lab.mini, removed)
    assert not groups.eligible(lab.mini, "home", lab.x.computer, "request")


def test_certificate_and_binding_are_both_required_even_when_id_matches(lab):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    wrong = g.Device(computer=lab.x.computer, signing=lab.x.signing, tls="b" * 64)
    stale = g.Registration(device=wrong, proof=lab.participants[0][0].proof)
    with pytest.raises(ValueError, match="binding"):
        groups.invite(lab.data, "bad", ((stale, ("worker",)), lab.participants[1]))

    accepted = full(lab)
    foreign = Ed25519PrivateKey.generate()
    forged_stop = g.retire(foreign, lab.owner, "home", accepted.body.revision + 1)
    with pytest.raises(ValueError):
        groups.apply(lab.desk, forged_stop)
    assert groups.status(lab.desk, "home")["state"] == "active"
    # Deposit a replacement invite under the same name, but from another issuer.
    alternate = g.propose(foreign, lab.owner, "home", 2, accepted.body.members, now=NOW, ttl=3600)
    with pytest.raises(ValueError):
        decide(lab.desk, alternate)
    assert groups.status(lab.desk, "home")["revision"] == 1


def test_lost_or_replaced_marker_fails_before_using_identity(lab):
    full(lab)
    path = lab.mini.settings.resolved_data_dir() / "groups" / "membership.lock"
    path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="marker"):
        groups.identity(lab.mini)
    assert not groups.eligible(lab.mini, "home", lab.x.computer, "request")


def test_review_rebinding_same_name_cannot_upgrade_stale_public_keys(lab):
    replacement = lab.base / "replacement"
    replacement.mkdir(mode=0o700)
    pair((lab.pairing, lab.owner), replacement, target=lab.x.computer)
    with pytest.raises(ValueError, match="binding"):
        full(lab)


def test_review_clock_crosses_confirmation_boundary_during_final_disk_sync(lab, monkeypatch):
    offer = invite(lab)
    grant = groups.finish(lab.data, "home", (decide(lab.desk, offer), decide(lab.mini, offer)))
    real = records._commit
    calls = []

    def slow(db):
        real(db)
        calls.append(True)
        if len(calls) == 2:
            lab.clock[0] = offer.body.confirm_by
            lab.clock[1] += 600 * offline_clock.NS

    with monkeypatch.context() as m:
        m.setattr(records, "_commit", slow)
        with pytest.raises(ValueError):
            groups.apply(lab.desk, grant)
    assert len(calls) >= 2
    assert not groups.eligible(lab.desk, "home", lab.y.computer, "transit")


def test_review_restore_of_main_registry_does_not_forget_known_revocation(lab):
    import sqlite3

    full(lab)
    with closing(sqlite3.connect(":memory:")) as saved:
        lab.store._conn.backup(saved)
        lab.store.computers.revoke(lab.x.computer)
        with pytest.raises(ValueError, match="binding"):
            groups.issuer_copy(lab.data, "home")
        saved.backup(lab.store._conn)
    assert lab.store.computers.grant_valid(lab.x.computer, 1)
    with pytest.raises(ValueError):
        groups.issuer_copy(lab.data, "home")
    removed = groups.retire(lab.data, "home")
    assert removed.body.revision == 2


def test_only_dispatcher_registration_sees_credential_bound_tag(lab):
    from acp_gateway.storage.computers import _digest

    registration = groups.identity(lab.desk)
    raw = g.encode(registration)
    assert g.decode(raw, g.Registration) == registration
    assert registration.proof not in repr(registration)
    token = (lab.desk.config_path.parent / "computer.key").read_text(encoding="ascii")
    for value in (token.encode(), _digest(token).encode(), bytes.fromhex(_digest(token))):
        assert value not in raw
    altered = g.Registration(device=registration.device, proof="0" * 64)
    with pytest.raises(ValueError, match="binding"):
        groups.invite(lab.data, "home", ((altered, ("worker",)), lab.participants[1]))
    grant = full(lab)
    for item in (grant, grant.offer, *grant.votes):
        blob = g.encode(item)
        assert all(
            value.encode() not in blob for value in (token, _digest(token), registration.proof)
        )
        assert b'"proof"' not in blob


def test_new_pairing_gets_its_own_membership_and_does_not_authorize_the_old_pc(lab):
    replacement = lab.base / "replacement"
    replacement.mkdir(mode=0o700)
    new = pair((lab.pairing, lab.owner), replacement, target=lab.x.computer)
    registration = groups.identity(new)
    offer = groups.invite(lab.data, "home", ((registration, ("worker",)), lab.participants[1]))
    assert offer.body.find(lab.x.computer).generation == 2
    with pytest.raises(ValueError):
        decide(lab.desk, offer)
    votes = decide(new, offer), decide(lab.mini, offer)
    grant = groups.finish(lab.data, "home", votes)
    groups.apply(new, grant)
    assert groups.eligible(new, "home", lab.y.computer, "request", incoming=True)
    with pytest.raises(ValueError):
        groups.apply(lab.desk, grant)


def test_late_decline_changes_only_matching_issuer_record(lab):
    first = invite(lab)
    second = invite(lab, name="guest")
    no = decide(lab.mini, first, False)
    with pytest.raises(ValueError, match="declined"):
        groups.finish(lab.data, "home", (no,))
    with pytest.raises(ValueError):
        groups.issuer_copy(lab.data, "home")
    assert groups.issuer_copy(lab.data, "guest") == second
