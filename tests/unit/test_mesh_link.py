"""Receipt-bound discovery handoff for a single directed, consenting pair."""

import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_link as link
from unit.test_mesh_group import NOW, example, sign


def exchange():
    issuer, desk, mini, offer = example()
    grant = g.finalize(issuer, offer, [sign(offer, desk), sign(offer, mini)], now=NOW)
    a, b = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    x = link.agree(grant, "desk", "mini", desk, a, now=NOW)
    y = link.agree(grant, "desk", "mini", mini, b, now=NOW)
    outgoing = link.seal(grant, x, y, desk, a, now=NOW)
    box = outgoing.document
    ticket = link.forward(grant, box, issuer, now=NOW)
    incoming = link.receive(grant, ticket, y, mini, b, now=NOW)
    proof = incoming.document
    final = link.confirm(grant, ticket, proof, issuer, now=NOW)
    return SimpleNamespace(**locals())


@pytest.fixture
def pair():
    return exchange()


def test_both_pcs_obtain_the_same_private_key_only_the_receipt_can_finish(pair):
    p = pair
    assert len(p.outgoing.secret) == 32 and p.incoming.secret == p.outgoing.secret
    assert p.x.body.scope == p.y.body.scope
    assert p.x.body.scope.code == p.grant.offer.code
    assert p.x.body.computer == "desk" and p.y.body.computer == "mini"
    assert p.box.id == p.proof.body.envelope
    for doc in (p.x, p.y, p.box, p.ticket, p.proof, p.final):
        assert g.decode(g.encode(doc), type(doc)) == doc
    p.final.verify(p.grant, p.box, now=NOW + 3599)
    assert p.final == link.confirm(p.grant, p.ticket, p.proof, p.issuer, now=NOW + 10)
    assert p.ticket == link.forward(p.grant, p.box, p.issuer, now=NOW + 10)
    assert link.receive(p.grant, p.ticket, p.y, p.mini, p.b, now=NOW + 10).document == p.proof


def test_discovery_documents_are_bounded_and_do_not_serialize_local_material(pair):
    p = pair
    parts = []
    for doc in (p.x, p.y, p.box, p.ticket, p.proof, p.final):
        encoded = g.encode(doc)
        assert len(encoded) <= 4096
        assert b"acpc_" not in encoded and b"private" not in encoded
        parts.append(encoded)
        changed = json.loads(encoded)
        changed["extra"] = 1
        with pytest.raises(ValueError):
            g.decode(json.dumps(changed, sort_keys=True, separators=(",", ":")).encode(), type(doc))
    blob = b"".join(parts) + repr((p.outgoing, p.incoming)).encode()
    for key in [
        p.outgoing.secret,
        *(k.private_bytes_raw() for k in (p.issuer, p.a, p.b, p.desk, p.mini)),
    ]:
        assert key not in blob and key.hex().encode() not in blob and repr(key).encode() not in blob
    assert p.x.body.delivery != p.y.body.delivery


def test_direction_role_and_exact_identity_are_mandatory(pair):
    p = pair
    fresh = X25519PrivateKey.generate()
    for a, b, who in [
        ("mini", "desk", p.mini),
        ("desk", "desk", p.desk),
        ("desk", "away", p.desk),
        ("desk", "mini", p.issuer),
        ("desk", "mini", Ed25519PrivateKey.generate()),
    ]:
        with pytest.raises(ValueError):
            link.agree(p.grant, a, b, who, fresh, now=NOW)
    for x, y, signer, secret in [
        (p.x, p.x, p.desk, p.a),
        (p.y, p.x, p.desk, p.a),
        (p.x, p.y, p.mini, p.a),
        (p.x, p.y, p.desk, p.b),
        (p.x, link.agree(p.grant, "desk", "mini", p.mini, p.a, now=NOW), p.desk, p.a),
    ]:
        with pytest.raises(ValueError):
            link.seal(p.grant, x, y, signer, secret, now=NOW)
    for user in [p.desk, p.mini]:
        with pytest.raises(ValueError):
            link.forward(p.grant, p.box, user, now=NOW)
        with pytest.raises(ValueError):
            link.confirm(p.grant, p.ticket, p.proof, user, now=NOW)
    for y, member, private in [
        (p.x, p.desk, p.a),
        (p.y, p.desk, p.b),
        (p.y, p.mini, fresh),
        (link.agree(p.grant, "desk", "mini", p.mini, fresh, now=NOW), p.mini, fresh),
    ]:
        with pytest.raises(ValueError):
            link.receive(p.grant, p.ticket, y, member, private, now=NOW)


@pytest.mark.parametrize("time", [NOW - 1, NOW + 3600, NOW + 3601])
def test_every_step_requires_the_group_term(pair, time):
    p = pair
    for f, args in [
        (link.agree, (p.grant, "desk", "mini", p.desk, p.a)),
        (link.seal, (p.grant, p.x, p.y, p.desk, p.a)),
        (link.forward, (p.grant, p.box, p.issuer)),
        (link.receive, (p.grant, p.ticket, p.y, p.mini, p.b)),
        (link.confirm, (p.grant, p.ticket, p.proof, p.issuer)),
        (p.final.verify, (p.grant, p.box)),
    ]:
        with pytest.raises(ValueError):
            f(*args, now=time)


def test_same_keys_in_a_later_revision_and_another_packet_cannot_mix(pair):
    p = pair
    v = g.propose(p.issuer, p.offer.body.owner, "home", 2, p.offer.body.members, now=NOW, ttl=3600)
    changed = g.finalize(p.issuer, v, [sign(v, p.desk), sign(v, p.mini)], now=NOW)
    for doc in [p.x, p.y, p.box, p.ticket]:
        with pytest.raises(ValueError):
            doc.verify(changed, now=NOW)
    with pytest.raises(ValueError):
        p.final.verify(changed, p.box, now=NOW)
    second = link.seal(p.grant, p.x, p.y, p.desk, p.a, now=NOW)
    assert second.secret != p.outgoing.secret and second.document.id != p.box.id
    mismatch = link.forward(p.grant, second.document, p.issuer, now=NOW)
    with pytest.raises(ValueError):
        link.confirm(p.grant, mismatch, p.proof, p.issuer, now=NOW)
    with pytest.raises(ValueError):
        p.final.verify(p.grant, second.document, now=NOW)


def edited(doc, value):
    raw = g.encode(doc)
    assert value.encode() in raw
    altered = ("0" if value[0] != "0" else "1") + value[1:]
    return g.decode(raw.replace(value.encode(), altered.encode(), 1), type(doc))


def test_each_signature_and_ciphertext_is_checked_before_an_ack(pair):
    p = pair
    for field in [
        p.x.signature,
        p.y.signature,
        p.box.signature,
        p.box.body.ciphertext,
        p.box.body.enc,
        p.x.body.delivery,
        p.y.body.delivery,
        p.ticket.signature,
    ]:
        bad = edited(p.ticket, field)
        with pytest.raises(ValueError):
            link.receive(p.grant, bad, p.y, p.mini, p.b, now=NOW)
    for field in [p.proof.signature, p.proof.body.envelope, p.final.signature]:
        with pytest.raises(ValueError):
            edited(p.final, field).verify(p.grant, p.box, now=NOW)
    with pytest.raises(ValueError):
        link.confirm(p.grant, p.ticket, edited(p.proof, p.proof.signature), p.issuer, now=NOW)
    other = exchange()
    with pytest.raises(ValueError):
        link.confirm(p.grant, p.ticket, other.proof, p.issuer, now=NOW)


def test_correctly_authorized_message_rejects_an_unreadable_body(pair):
    # Simulate the sending app signing an invalid delivery after an I/O fault.
    # Agreement, identity and issuer checks must not suffice to issue a receipt.
    p = pair
    unexpected = p.box.body.model_copy(update={"ciphertext": "00" * 48})
    different = link.Envelope(
        body=unexpected, signature=p.desk.sign(link._OFFER + g.encode(unexpected)).hex()
    )
    ticket = link.forward(p.grant, different, p.issuer, now=NOW)
    with pytest.raises(ValueError, match="cannot open discovery key"):
        link.receive(p.grant, ticket, p.y, p.mini, p.b, now=NOW)


def test_late_discovery_uses_the_group_term_and_maximum_public_names():
    issuer, desk, mini = (Ed25519PrivateKey.generate() for _ in range(3))
    client, relay = "a" * 64, "b" * 64
    members = tuple(
        g.Member(
            device=g.Device(computer=name, signing=g.public_key(key), tls=f"{i:064x}"),
            generation=2**53 - 1,
            roles=g.ROLES,
        )
        for i, (name, key) in enumerate([(client, desk), (relay, mini)])
    )
    offer = g.propose(
        issuer, "owner_" + "f" * 32, "g" * 64, 2**53 - 1, members, now=NOW, ttl=g.MAX_TERM
    )
    group = g.finalize(issuer, offer, [sign(offer, desk), sign(offer, mini)], now=NOW)
    now = NOW + g.MAX_TERM - 1
    a, b = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    x = link.agree(group, client, relay, desk, a, now=now)
    y = link.agree(group, client, relay, mini, b, now=now)
    box = link.seal(group, x, y, desk, a, now=now).document
    ticket = link.forward(group, box, issuer, now=now)
    assert len(g.encode(ticket)) <= 4096
    proof = link.receive(group, ticket, y, mini, b, now=now).document
    link.confirm(group, ticket, proof, issuer, now=now).verify(group, box, now=now)
    with pytest.raises(ValueError):
        link.confirm(group, ticket, proof, issuer, now=now + 1)


def test_delivery_key_type_is_checked_before_issuing_consent(pair):
    p = pair
    with pytest.raises(ValueError):
        link.agree(p.grant, "desk", "mini", p.mini, p.mini, now=NOW)
    with pytest.raises(ValueError):
        link.agree(p.grant, "desk", "mini", p.mini, p.b.public_key(), now=NOW)
    with pytest.raises(ValueError):
        link.seal(p.grant, p.x, p.y, p.desk, p.desk, now=NOW)
    with pytest.raises(ValueError):
        link.receive(p.grant, p.ticket, p.y, p.mini, p.mini, now=NOW)
