"""CLI-only handoff. No process starts a listener, contacts peers or runs a task."""

from __future__ import annotations

import json
import os

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_membership as groups
from unit.test_mesh_membership import lab as lab


@pytest.fixture
def console(lab, capsys):
    directory = lab.base / "exchange"
    directory.mkdir(mode=0o700)
    server = lab.base / "dispatcher.yaml"
    server.write_text(json.dumps({"data_dir": str(lab.data)}), encoding="utf-8")

    def invoke(machine, *args, status=0, text=False):
        config = machine.config_path if machine else server
        cli = ["--config", str(config), "mesh", "group", *(str(i) for i in args)]
        result = main(cli if text else [*cli, "--json"])
        output = capsys.readouterr()
        assert result == status, output.err
        assert all(
            w not in output.out + output.err for w in ("acpc_", "Authorization", "private-key")
        )
        if status:
            assert not output.out
            return output.err
        return output.out if text else json.loads(output.out)

    return directory, invoke


def propose(lab, console):
    folder, cli = console
    left, right = folder / "desk.public", folder / "mini.public"
    for pc, path in ((lab.desk, left), (lab.mini, right)):
        shown = cli(pc, "identity", "--out", path)
        document = g.decode(path.read_bytes(), g.Registration)
        assert document.device.computer == shown["computer"]
        assert document.proof not in repr(shown)
    proposal = folder / "invite"
    display = cli(
        None,
        "invite",
        "home",
        "--member",
        left,
        "worker",
        "--member",
        right,
        "relay,controller",
        "--out",
        proposal,
    )
    assert display["group"] == "home" and display["revision"] == 1
    assert display["state"] == "proposed"
    return proposal, display["code"]


def test_cli_full_exchange_with_roles_then_a_lost_device(lab, console):
    folder, cli = console
    invite, code = propose(lab, console)
    for registration, _ in lab.participants:
        assert registration.proof.encode() not in invite.read_bytes()
    users = [(lab.desk, "worker"), (lab.mini, "controller,relay")]
    votes = []
    for i, (machine, roles) in enumerate(users):
        detail = cli(machine, "inspect", invite)
        assert detail["code"] == code and len(detail["members"]) == 2
        assert detail["confirm_by"] < detail["until"]
        target = folder / f"vote{i}"
        votes.append(target)
        data = cli(machine, "accept", invite, "--compare", code, "--roles", roles, "--out", target)
        assert data["state"] == "approved"
        assert cli(machine, "status", "home")["state"] == "approved"
    grant = folder / "grant"
    cli(None, "finish", "home", "--vote", votes[1], "--vote", votes[0], "--out", grant)
    again = folder / "again"
    cli(None, "export", "home", "--issuer", "--out", again)
    assert grant.read_bytes() == again.read_bytes()
    for machine, _ in users:
        assert cli(machine, "apply", grant)["state"] == "active"
    args = ("check", "home", lab.x.computer)
    assert cli(lab.mini, *args, "request")["compatible"] is True
    assert cli(lab.mini, *args, "view")["compatible"] is False
    assert cli(lab.desk, "check", "home", lab.y.computer, "request", "--incoming")["compatible"]
    assert cli(lab.mini, "leave", "home")["state"] == "left"
    assert not cli(lab.mini, *args, "request")["compatible"]
    assert "pending" in cli(lab.mini, "apply", grant, status=1)
    stop = folder / "group-closed"
    lab.store.computers.revoke(lab.y.computer)
    assert cli(None, "retire", "home", "--out", stop)["state"] == "retired"
    assert cli(lab.desk, "apply", stop)["state"] == "retired"
    assert "retired" in cli(lab.desk, "status", "home", "--lang", "en", text=True)


def test_wrong_role_refusal_replay_and_privacy(lab, console):
    folder, cli = console
    invite, code = propose(lab, console)
    out = folder / "answer"
    wrong = cli(
        lab.desk,
        "accept",
        invite,
        "--compare",
        code,
        "--roles",
        "worker,relay",
        "--out",
        out,
        status=1,
    )
    assert "role" in wrong and not out.exists()
    assert "comparison" in cli(
        lab.desk,
        "accept",
        invite,
        "--compare",
        "f" * 64,
        "--roles",
        "worker",
        "--out",
        out,
        status=1,
    )
    assert not out.exists()
    cli(lab.desk, "decline", invite, "--compare", code, "--out", out)
    duplicate = folder / "again"
    cli(lab.desk, "export", "home", "--out", duplicate)
    assert duplicate.read_bytes() == out.read_bytes()
    assert "declined" in cli(
        None, "finish", "home", "--vote", out, "--out", folder / "grant", status=1
    )
    assert not (folder / "grant").exists()
    assert cli(lab.desk, "status", "home")["state"] == "declined"
    assert "version" in cli(
        lab.desk,
        "accept",
        invite,
        "--compare",
        code,
        "--roles",
        "worker",
        "--out",
        folder / "retry",
        status=1,
    )
    assert not (folder / "retry").exists()


def test_group_files_are_bounded_private_and_never_overwritten(lab, console):
    folder, cli = console
    invite, code = propose(lab, console)
    output = folder / "exists"
    output.touch(mode=0o600)
    output.write_bytes(b"keep")
    args = ("accept", invite, "--compare", code, "--roles", "worker", "--out")
    assert cli(lab.desk, *args, output, status=1)
    assert output.read_bytes() == b"keep"
    assert cli(lab.desk, *args, folder / "answer")["state"] == "approved"
    for content in [
        b"private-key",
        b"x" * (g.MAX_DOCUMENT + 1),
        b"",
        invite.read_bytes() + b"\x00",
    ]:
        output.write_bytes(content)
        assert cli(lab.mini, "inspect", output, status=1)
    if os.name == "posix":
        output.chmod(0o644)
        output.write_bytes(invite.read_bytes())
        assert cli(lab.mini, "inspect", output, status=1)
        link = folder / "redirect"
        link.symlink_to(invite)
        assert cli(lab.mini, "inspect", link, status=1)
        shared = folder / "copy"
        os.link(invite, shared)
        assert cli(lab.mini, "inspect", shared, status=1)


def test_qr_is_only_a_comparison_fingerprint_and_conveys_no_vote(lab, console, monkeypatch):
    import segno

    _, cli = console
    invite, code = propose(lab, console)
    seen = []
    create = segno.make_qr

    def watch(payload, *a, **kw):
        seen.append(payload)
        return create(payload, *a, **kw)

    monkeypatch.setattr(segno, "make_qr", watch)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    screen = cli(lab.mini, "inspect", invite, "--qr", "--lang", "ru", text=True)
    assert seen == ["ACP-GROUP-V1:" + code.upper()]
    assert "Сверьте" in screen and "пульт" in screen and "посредник" in screen
    assert "Срок" in screen and code in screen
    with pytest.raises(ValueError):
        groups.member_copy(lab.mini, "home")


def test_maximum_signed_roster_round_trips_as_a_private_file(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from acp_gateway.cli.mesh_group_files import output, read

    folder = tmp_path / "exchange"
    folder.mkdir(mode=0o700)
    path = folder / "grant"
    issuer = Ed25519PrivateKey.generate()
    keys = [Ed25519PrivateKey.generate() for _ in range(g.MAX_MEMBERS)]
    members = tuple(
        g.Member(
            device=g.Device(computer=f"p{i:063}", signing=g.public_key(k), tls=f"{i:064x}"),
            generation=2**53 - 1,
            roles=g.ROLES,
        )
        for i, k in enumerate(keys)
    )
    now = 1798000000
    offer = g.propose(issuer, "owner_" + "f" * 32, "g" * 64, 2**53 - 1, members, now=now, ttl=86400)
    votes = tuple(g.respond(offer, k, offer.code, approve=True, now=now) for k in keys)
    grant = g.finalize(issuer, offer, votes, now=now)
    assert 8192 < len(g.encode(grant)) <= g.MAX_DOCUMENT
    with output(path) as write:
        write(grant)
    assert read(path, g.Grant) == grant


def test_incomplete_output_is_removed_and_cannot_repeat_an_approval(lab, console, monkeypatch):
    folder, cli = console
    invite, code = propose(lab, console)
    target = folder / "interrupted"

    fsync = os.fsync

    def fail(fd):
        if os.path.samestat(target.stat(), os.fstat(fd)):
            raise OSError("private-key")
        fsync(fd)

    args = ("accept", invite, "--compare", code, "--roles", "worker", "--out", target)
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        assert "export" in cli(lab.desk, *args, status=1)
    assert not target.exists()
    assert "version" in cli(lab.desk, *args, status=1)
    cli(lab.desk, "export", "home", "--out", target)
    assert g.decode(target.read_bytes(), g.Vote).approve


def test_explicit_choices_and_qr_are_not_accepted_in_batch(lab, console, monkeypatch):
    folder, cli = console
    invite, code = propose(lab, console)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert "terminal" in cli(lab.desk, "inspect", invite, "--qr", status=1)
    assert "terminal" in cli(lab.desk, "inspect", invite, "--qr", text=True, status=1)
    target = folder / "vote"
    for role in ["worker,worker", "worker,", "owner", "*", "worker,viewer"]:
        assert "role" in cli(
            lab.desk,
            "accept",
            invite,
            "--compare",
            code,
            "--roles",
            role,
            "--out",
            target,
            status=1,
        )
        assert not target.exists()
    cli(lab.desk, "accept", invite, "--compare", code.upper(), "--roles", "worker", "--out", target)
    assert target.exists()


def test_roles_checked_against_the_actual_signer_if_profile_changes(lab, console, monkeypatch):
    from acp_gateway.connectors.launch import ConnectorLaunch

    folder, cli = console
    invite, code = propose(lab, console)
    target = folder / "response"
    previous = ConnectorLaunch.from_saved(lab.desk)
    actual = ConnectorLaunch.from_saved(lab.mini)
    calls = []

    def changed(cfg):
        calls.append(cfg)
        return previous if len(calls) == 1 else actual

    with monkeypatch.context() as patch:
        patch.setattr(ConnectorLaunch, "from_saved", staticmethod(changed))
        cli(
            lab.mini,
            "accept",
            invite,
            "--compare",
            code,
            "--roles",
            "worker",
            "--out",
            target,
            status=1,
        )
    assert not target.exists()
    with pytest.raises(ValueError):
        groups.member_copy(lab.mini, "home")


def test_flush_and_close_failures_preserve_recovery_advice(tmp_path, monkeypatch):
    from acp_gateway.cli.mesh_group_files import output
    from unit.test_mesh_group import example

    _, _, _, packet = example()
    folder = tmp_path / "exchange"
    folder.mkdir(mode=0o700)
    target = folder / "saved"
    original = os.fdopen

    class BrokenOutput:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()
            raise OSError("private-key close")

        def write(self, raw):
            return self.stream.write(raw)

        def flush(self):
            raise OSError("private-key flush")

    def wrap(fd, mode, *args, **kwargs):
        stream = original(fd, mode, *args, **kwargs)
        if mode == "wb" and os.path.samestat(target.stat(), os.fstat(fd)):
            return BrokenOutput(stream)
        return stream

    monkeypatch.setattr(os, "fdopen", wrap)
    with pytest.raises(ValueError, match="group export"), output(target) as write:
        write(packet)
    assert not target.exists()
