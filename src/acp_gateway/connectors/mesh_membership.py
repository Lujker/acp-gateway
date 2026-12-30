"""Owner and member operations over local copies. No group listener or task grant."""

from __future__ import annotations

import hmac
import sqlite3
from contextlib import closing

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import offline
from acp_gateway.connectors.control import read_credential
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.mesh_group_store import open_groups
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.storage.db import DB_FILENAME, Store, _migrations
from acp_gateway.windows_acl import preflight_checks

_BINDING_ERROR = "current pairing binding required for every computer"


class _BindingChanged(ValueError):
    pass


def _proof(credential, device):
    # Prove this registration to the existing pairing authority only. Neither
    # the connector bearer nor its database verifier belongs in any document.
    message = b"acpgw.group.registration.v1\x00" + g.encode(device)
    return hmac.digest(credential.encode("ascii"), message, "sha256").hex()


def _registry(data, devices, *, register=False):
    """Read one snapshot of existing owner bindings. Never initialize or migrate."""
    path = (data / DB_FILENAME).absolute()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            store = Store(conn)
            if store.schema_version != _migrations()[-1][0]:
                raise ValueError("use a matching dispatcher database")
            owner = conn.execute("SELECT owner_id FROM pairing_owner WHERE singleton=1").fetchone()
            if owner is None:
                raise _BindingChanged(_BINDING_ERROR)
            members = []
            for profile, roles in devices:
                if register and not isinstance(profile, g.Registration):
                    raise ValueError(_BINDING_ERROR)
                device = profile.device if register else profile
                row = conn.execute(
                    "SELECT b.generation FROM pairing_bindings b "
                    "WHERE b.computer_id=? AND b.owner_id=?",
                    (device.computer, owner[0]),
                ).fetchone()
                if not row or not store.computers.grant_valid(device.computer, row[0]):
                    raise _BindingChanged(_BINDING_ERROR)
                if register:
                    _verify_registration(store, conn, profile, owner[0], row[0])
                members.append(g.Member(device=device, roles=roles, generation=row[0]))
            return owner[0], tuple(sorted(members, key=lambda m: m.device.computer))
    except sqlite3.Error:
        raise ValueError("dispatcher registry unavailable") from None


def _verify_registration(store, conn, profile, owner, generation):
    """Only an acknowledged pairing can attest the signing key for this generation."""
    name = profile.device.computer
    active = conn.execute(
        "SELECT credential FROM pairing_requests WHERE owner_id=? AND computer_id=? "
        "AND generation=? AND state='active' LIMIT 2",
        (owner, name, generation),
    ).fetchall()
    if len(active) != 1 or not isinstance(active[0][0], str):
        raise ValueError(_BINDING_ERROR)
    credential = active[0][0]
    if store.computers.authorize(name, credential) != generation or not hmac.compare_digest(
        profile.proof, _proof(credential, profile.device)
    ):
        raise ValueError(_BINDING_ERROR)


def _current_bindings(data, body, *, ledger=None):
    try:
        owner, members = _registry(data, [(m.device, m.roles) for m in body.members])
        if owner != body.owner or members != body.members:
            raise _BindingChanged(_BINDING_ERROR)
    except _BindingChanged:
        if ledger is not None:
            ledger.changed("issuer", name=body.group)
        raise


def _issuer(ledger, owner, *, create=False):
    row = ledger.db.execute("SELECT issuer_owner,issuer_key FROM policy WHERE id=1").fetchone()
    if row[0] is None and create:
        key = Ed25519PrivateKey.generate()
        ledger.db.execute(
            "UPDATE policy SET issuer_owner=?,issuer_key=? WHERE id=1",
            (owner, key.private_bytes_raw()),
        )
        return key
    if row[0] != owner or not row[1]:
        raise ValueError("local group issuer changed")
    return Ed25519PrivateKey.from_private_bytes(row[1])


def invite(data, name, participants, *, ttl=3600):
    if not 2 <= len(participants) <= g.MAX_MEMBERS:
        raise ValueError("expected 2 to 16 participants")
    owner, members = _registry(data, participants, register=True)
    with open_groups(data, create=True) as ledger:
        ledger.require_time()
        key = _issuer(ledger, owner, create=True)
        previous = ledger.get("issuer", name, optional=True)
        revision = 1 if previous is None else previous["revision"] + 1
        offer = g.propose(key, owner, name, revision, members, now=ledger.utc, ttl=ttl)
        _current_bindings(data, offer.body)
        ledger.replace("issuer", offer, "proposed", offer)
        return offer


def finish(data, name, votes):
    with open_groups(data) as ledger:
        ledger.require_time()
        row = ledger.get("issuer", name)
        if row["state"] != "proposed":
            raise ValueError("invitation is no longer pending")
        offer = g.decode(row["packet"], g.Offer)
        ledger.same_group(row, offer.body)
        key = _issuer(ledger, row["owner"])
        for vote in votes:
            vote.verify(offer)
            if not vote.approve:
                ledger.db.execute(
                    "UPDATE membership SET state='declined',packet=NULL WHERE "
                    "side='issuer' AND name=?",
                    (name,),
                )
                ledger.db.commit()
                raise ValueError("member declined this invitation")
        grant = g.finalize(key, offer, votes, now=ledger.utc)
        _current_bindings(data, grant.body, ledger=ledger)
        ledger.activate("issuer", grant)
        return grant


def retire(data, name):
    """A lost PC or uncertain clock cannot prevent its owner from retiring a group."""
    with open_groups(data) as ledger:
        row = ledger.get("issuer", name)
        if row["state"] == "retired":
            return g.decode(row["packet"], g.Retirement)
        key = _issuer(ledger, row["owner"])
        result = g.retire(key, row["owner"], name, row["revision"] + 1)
        ledger.replace("issuer", result, "retired", result)
        return result


def issuer_copy(data, name):
    with open_groups(data) as ledger:
        row = ledger.get("issuer", name)
        if row["state"] == "retired":
            return g.decode(row["packet"], g.Retirement)
        ledger.require_time()
        if row["state"] not in ("proposed", "active"):
            raise ValueError("no live offer or grant")
        packet = g.decode(row["packet"], g.Grant if row["state"] == "active" else g.Offer)
        ledger.same_group(row, packet.body)
        _current_bindings(data, packet.body, ledger=ledger)
        ledger.refresh()
        ledger.require_time()
        if ledger.get("issuer", name)["state"] != row["state"]:
            raise ValueError("group record expired during binding check")
        return packet


def _local(cfg, ledger, *, create=False):
    """Bind the independent signing key to this private enrollment and TLS pin."""
    launch = ConnectorLaunch.from_saved(cfg)
    if not launch.dispatcher_url.startswith("wss://"):
        ledger.changed("member")
        raise ValueError("group membership requires a saved secure dispatcher connection")
    with preflight_checks():
        credential = read_credential(launch.token_file)
        computer, tag = offline.enrollment(launch, credential)
        mesh = MeshIdentity(cfg.settings.resolved_data_dir())
        cert = mesh.current()
    if cert.computer != computer:
        ledger.changed("member")
        raise ValueError("mesh identity differs from local enrollment")
    pin = cert.fingerprint.replace(":", "").lower()
    scope = tag + bytes.fromhex(pin)
    row = ledger.db.execute("SELECT scope,device_key FROM policy WHERE id=1").fetchone()
    if row[0] != scope:
        if row[0] is not None:
            ledger.changed("member")
        if not create:
            raise ValueError("group identity missing or changed")
        key = Ed25519PrivateKey.generate()
        ledger.db.execute(
            "UPDATE policy SET scope=?,device_key=? WHERE id=1", (scope, key.private_bytes_raw())
        )
    else:
        key = Ed25519PrivateKey.from_private_bytes(row[1])
    device = g.Device(computer=computer, tls=pin, signing=g.public_key(key))
    if create:
        return g.Registration(device=device, proof=_proof(credential, device)), key
    return device, key


def identity(cfg):
    with open_groups(cfg.settings.resolved_data_dir(), create=True) as ledger:
        return _local(cfg, ledger, create=True)[0]


def _member(cfg, device, body):
    member = body.find(device.computer)
    if not member or member.device != device:
        raise ValueError("membership is for a different computer or key")
    mesh = cfg.settings.connector.mesh
    if mesh and mesh.relay_only and member.roles != ("relay",):
        raise ValueError("relay-only computer cannot accept other roles")
    return member


def decide(cfg, offer, comparison, *, approve, cap=3600, expected_roles=None):
    with open_groups(cfg.settings.resolved_data_dir()) as ledger:
        ledger.require_time()
        device, key = _local(cfg, ledger)
        member = _member(cfg, device, offer.body)
        if expected_roles is not None and expected_roles != member.roles:
            raise ValueError("accepted roles must match this computer's invitation exactly")
        vote = g.respond(offer, key, comparison, approve=approve, now=ledger.utc)
        ledger.replace("member", offer, "approved" if approve else "declined", vote, cap=cap)
        return vote


def apply(cfg, packet):
    with open_groups(cfg.settings.resolved_data_dir()) as ledger:
        name = packet.body.group
        row = ledger.get("member", name)
        ledger.same_group(row, packet.body)
        if isinstance(packet, g.Retirement):
            ledger.replace("member", packet, "retired", None)
            return
        ledger.require_time()
        device, _ = _local(cfg, ledger)
        _member(cfg, device, packet.body)
        ledger.activate("member", packet)


def leave(data, name):
    with open_groups(data) as ledger:
        ledger.get("member", name)
        ledger.db.execute(
            "UPDATE membership SET state='left',packet=NULL WHERE side='member' AND name=?", (name,)
        )


def _read_member(cfg, ledger, name):
    row = ledger.get("member", name)
    if row["state"] not in ("approved", "active", "declined"):
        return row, None, None
    device, _ = _local(cfg, ledger)
    ledger.refresh()
    row = ledger.get("member", name)
    if row["state"] == "expired":
        return row, None, None
    if row["state"] == "active":
        grant = g.decode(row["packet"], g.Grant)
        ledger.same_group(row, grant.body)
        if grant.body.revision != row["revision"] or grant.offer.code != row["code"]:
            raise ValueError("mismatched group revision")
        _member(cfg, device, grant.body)
        return row, device, grant
    vote = g.decode(row["packet"], g.Vote)
    if vote.computer != device.computer or vote.code != row["code"]:
        raise ValueError("mismatched group response")
    return row, device, vote


def member_copy(cfg, name):
    with open_groups(cfg.settings.resolved_data_dir()) as ledger:
        _, _, packet = _read_member(cfg, ledger, name)
        if not packet:
            raise ValueError("no live local response or grant")
        return packet


def status(cfg, name):
    with open_groups(cfg.settings.resolved_data_dir()) as ledger:
        row, device, packet = _read_member(cfg, ledger, name)
        info = {"group": row["name"], "revision": row["revision"], "state": row["state"]}
        if isinstance(packet, g.Grant):
            info.update(
                computer=device.computer,
                roles=packet.body.find(device.computer).roles,
                valid_until=row["valid_until"],
            )
        return info


def eligible(cfg, name, peer, action, *, incoming=False):
    """Role preview only. No path, pin, peer authentication or task permission is implied."""
    try:
        with open_groups(cfg.settings.resolved_data_dir()) as ledger:
            ledger.require_time()
            _, device, packet = _read_member(cfg, ledger, name)
            if not isinstance(packet, g.Grant):
                return False
            first, second = (peer, device.computer) if incoming else (device.computer, peer)
            return packet.eligible(first, second, action, now=ledger.utc)
    except (ValueError, OSError):
        return False
