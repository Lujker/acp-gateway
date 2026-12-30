"""Two approvals, a closed role matrix and independent issuer/device signatures."""

import itertools
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from acp_gateway.connectors import mesh_group as g

NOW = 1_798_000_000
OWNER = "owner_" + "a" * 32


def device(name, key, pin):
    return g.Device(computer=name, signing=g.public_key(key), tls=pin * 64)


def example():
    issuer, a, b = [Ed25519PrivateKey.generate() for _ in range(3)]
    members = (
        g.Member(device=device("desk", a, "1"), generation=1, roles=("worker",)),
        g.Member(device=device("mini", b, "2"), generation=1, roles=("controller", "relay")),
    )
    offer = g.propose(issuer, OWNER, "home", 1, members, now=NOW, ttl=3600)
    return issuer, a, b, offer


@pytest.fixture
def roster():
    return example()


def sign(offer, key, approve=True, now=NOW):
    return g.respond(offer, key, offer.code, approve=approve, now=now)


def test_group_needs_all_compared_devices_and_the_issuer(roster):
    issuer, a, b, offer = roster
    assert len(offer.code) == 64
    certified = g.decode(g.encode(offer), g.Offer)
    assert certified == offer and certified.code == offer.code
    with pytest.raises(ValueError, match="comparison"):
        g.respond(offer, a, "0" * 64, approve=True, now=NOW)
    with pytest.raises(ValueError):
        sign(offer, issuer)
    va, vb = sign(offer, a), sign(offer, b)
    for votes in ((), (va,), (va, va), (vb, vb, va), (va, sign(offer, b, False))):
        with pytest.raises(ValueError):
            g.finalize(issuer, offer, votes, now=NOW)
    with pytest.raises(ValueError):
        g.finalize(a, offer, (va, vb), now=NOW)
    grant = g.finalize(issuer, offer, (vb, va), now=NOW)
    assert g.decode(g.encode(grant), g.Grant) == grant
    assert grant == g.finalize(issuer, offer, (va, vb), now=NOW)
    assert grant.offer == offer
    assert grant.votes == (va, vb)


def test_signatures_cannot_cross_enrollments_roles_groups_or_rounds(roster):
    issuer, a, b, offer = roster
    votes = sign(offer, a), sign(offer, b)
    members = offer.body.members
    changed = g.Member(device=members[0].device, generation=1, roles=("relay", "worker"))
    replacement = g.Member(device=members[0].device, generation=2, roles=("worker",))
    for owner, group, revision, items in (
        (OWNER, "home", 1, members),
        (OWNER, "home", 2, members),
        ("owner_" + "b" * 32, "home", 1, members),
        (OWNER, "lab", 1, members),
        (OWNER, "home", 1, (changed, members[1])),
        (OWNER, "home", 1, (replacement, members[1])),
    ):
        other = g.propose(issuer, owner, group, revision, items, now=NOW, ttl=3600)
        assert other.code != offer.code
        with pytest.raises(ValueError):
            g.finalize(issuer, other, votes, now=NOW)


@pytest.mark.parametrize("delta", [-1, 0, 599, 600, 3599, 3600])
def test_invitation_and_local_lease_have_separate_exclusive_deadlines(roster, delta):
    issuer, a, b, offer = roster
    votes = sign(offer, a), sign(offer, b)
    grant = g.finalize(issuer, offer, votes, now=NOW)
    t = NOW + delta
    if 0 <= delta < 600:
        assert sign(offer, a, now=t) == votes[0]
        assert g.finalize(issuer, offer, votes, now=t) == grant
    else:
        with pytest.raises(ValueError):
            sign(offer, a, now=t)
        with pytest.raises(ValueError):
            g.finalize(issuer, offer, votes, now=t)
    assert grant.body.in_term(t) == (0 <= delta < 3600)


def test_binding_and_credential_material_do_not_leak_or_get_parsed(roster):
    issuer, a, b, offer = roster
    grant = g.finalize(issuer, offer, (sign(offer, a), sign(offer, b)), now=NOW)
    blob = g.encode(grant)
    for key in (issuer, a, b):
        assert key.private_bytes_raw() not in blob
        assert key.private_bytes_raw().hex().encode() not in blob
    for extra in (b"secret", b"acpc_" + b"x" * 43, b"hidden-alias"):
        with pytest.raises(ValueError) as failure:
            g.decode(b'{"token":"' + extra + b'",' + blob[1:], g.Grant)
        assert extra.decode() not in str(failure.value)
    for value in (
        b"",
        b"[]",
        b"\x00",
        b"{" * 256,
        blob + b" ",
        blob + b"\n" + blob,
        b'{"x":0,' + blob[1:],
        b'{"offer":null,' + blob[1:],
        b" " * 100000,
    ):
        with pytest.raises(ValueError):
            g.decode(value, g.Grant)
    with pytest.raises(ValueError):
        g.decode(blob, g.Offer)
    with pytest.raises(ValueError):
        g.Device(computer="acpc_" + "z" * 43, tls="3" * 64, signing=g.public_key(a))


def test_editing_valid_json_breaks_individual_signatures_and_activation(roster):
    issuer, a, b, offer = roster
    grant = g.finalize(issuer, offer, (sign(offer, a), sign(offer, b)), now=NOW)
    blob = g.encode(grant)
    for source, replacement in (
        (b'"home"', b'"work"'),
        (b'"desk"', b'"work"'),
        (b'"relay"', b'"viewer"'),
        (b'"generation":1', b'"generation":2'),
        (b'"generation":1', b'"generation":true'),
        (b'"generation":1', b'"generation":1.0'),
        (b'"approve":true', b'"approve":false'),
        (b"1" * 64, b"2" * 64),
        (b'"revision":1', b'"revision":9'),
    ):
        assert source in blob
        with pytest.raises(ValueError):
            g.decode(blob.replace(source, replacement, 1), g.Grant)
    for value in (grant.signature, grant.offer.signature, grant.votes[0].signature):
        with pytest.raises(ValueError):
            g.decode(blob.replace(value.encode(), b"f" * 128), g.Grant)
    packet = json.loads(blob)
    packet["votes"].reverse()
    with pytest.raises(ValueError):
        g.decode(json.dumps(packet, separators=(",", ":"), sort_keys=True).encode(), g.Grant)


def test_dispatcher_cannot_be_a_member_or_duplicate_a_person(roster):
    issuer, a, b, offer = roster
    left, right = offer.body.members
    for roles in ((), ("dispatcher",), ("worker", "worker"), ("worker", "relay"), ("owner",)):
        with pytest.raises(ValueError):
            g.Member(device=left.device, generation=1, roles=roles)
    for bad in (
        device("desk", b, "2"),
        device("other", a, "2"),
        device("other", b, "1"),
        device("other", issuer, "2"),
    ):
        member = g.Member(device=bad, generation=1, roles=("worker",))
        with pytest.raises(ValueError):
            g.propose(issuer, OWNER, "home", 1, (left, member), now=NOW, ttl=3600)
    for members in ((left,), (right, left), (left, left), (left,) * 17):
        with pytest.raises(ValueError):
            g.propose(issuer, OWNER, "home", 1, members, now=NOW, ttl=3600)
    for ttl in (0, -1, True, 86401):
        with pytest.raises(ValueError):
            g.propose(issuer, OWNER, "home", 1, (left, right), now=NOW, ttl=ttl)


def test_all_25_pairs_and_explicit_combinations_still_need_local_consent(roster):
    issuer, a, b, offer = roster
    names = ("controller", "custodian", "relay", "viewer", "worker")
    for first, second, action in itertools.product(
        names, names, ("request", "view", "transit", "carry", "issue", "revoke")
    ):
        expected = {
            "request": first == "controller" and second == "worker",
            "view": first == "viewer" and second == "worker",
            "transit": second == "relay",
            "carry": first == "worker" and second == "custodian",
        }.get(action, False)
        assert g.compatible((first,), (second,), action) is expected
    grant = g.finalize(issuer, offer, (sign(offer, a), sign(offer, b)), now=NOW)
    assert grant.eligible("mini", "desk", "request", now=NOW)
    assert grant.eligible("desk", "mini", "transit", now=NOW)
    assert not grant.eligible("mini", "desk", "view", now=NOW)
    assert not grant.eligible("mini", "mini", "transit", now=NOW)
    assert not grant.eligible("desk", "foreign", "transit", now=NOW)
    assert not grant.eligible("mini", "desk", "request", now=NOW + 3600)
    assert not g.compatible(("dispatcher",), ("relay",), "transit")


def test_retirement_is_authenticated_and_belongs_to_one_group(roster):
    issuer, _, b, offer = roster
    stop = g.retire(issuer, OWNER, "home", 2)
    assert g.decode(g.encode(stop), g.Retirement) == stop
    assert stop.body.issuer == offer.body.issuer
    for field in ("owner", "group", "revision", "issuer"):
        x = json.loads(g.encode(stop))
        x["body"][field] = {
            "owner": "owner_" + "b" * 32,
            "group": "other",
            "revision": 3,
            "issuer": g.public_key(b),
        }[field]
        with pytest.raises(ValueError):
            g.decode(json.dumps(x, separators=(",", ":"), sort_keys=True).encode(), g.Retirement)


def test_largest_roster_is_bounded_and_votes_match_sorted_signers():
    issuer = Ed25519PrivateKey.generate()
    keys = [Ed25519PrivateKey.generate() for _ in range(g.MAX_MEMBERS)]
    members = tuple(
        g.Member(
            device=g.Device(
                computer="p" + str(i).zfill(63), signing=g.public_key(key), tls=f"{i + 1:064x}"
            ),
            generation=2**53 - 1,
            roles=g.ROLES,
        )
        for i, key in enumerate(keys)
    )
    offer = g.propose(issuer, OWNER, "g" * 64, 2**53 - 1, members, now=NOW, ttl=86400)
    votes = tuple(sign(offer, k) for k in keys)
    for vote in votes:
        vote.verify(offer)
    grant = g.finalize(issuer, offer, tuple(reversed(votes)), now=NOW)
    raw = g.encode(grant)
    assert len(raw) <= g.MAX_DOCUMENT
    assert g.decode(raw, g.Grant) == grant


def test_each_combination_is_the_union_of_only_its_explicit_pairs():
    choices = [
        c for size in range(1, len(g.ROLES) + 1) for c in itertools.combinations(g.ROLES, size)
    ]
    for left, right in itertools.product(choices, repeat=2):
        for action in ("view", "transit", "request", "carry", "issue", "revoke"):
            assert g.compatible(left, right, action) == any(
                g.compatible((a,), (b,), action) for a, b in itertools.product(left, right)
            )


@pytest.mark.parametrize("prefix", ["", "pc-"])
def test_name_validation_is_shared_by_every_public_document(prefix, roster):
    issuer, a, _, offer = roster
    name = prefix + "acpc_" + "w" * 43
    examples = [
        (g.Vote, sign(offer, a), b'"desk"'),
        (g.Device, offer.body.members[0].device, b'"desk"'),
        (g.GroupVersion, g.retire(issuer, OWNER, "home", 2).body, b'"home"'),
    ]
    for kind, original, old in examples:
        raw = g.encode(original).replace(old, json.dumps(name).encode())
        with pytest.raises(ValueError) as err:
            g.decode(raw, kind)
        assert name not in str(err.value)
