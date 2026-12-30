"""CLI handoff for discovery without touching existing network configuration."""

import json
import re

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_link as link
from unit.test_mesh_link_exchange import location, records
from unit.test_mesh_link_exchange import pcs as pcs
from unit.test_mesh_membership import lab as lab


@pytest.fixture
def commands(pcs, capsys):
    server = pcs.base / "owner.yaml"
    server.write_text(json.dumps({"data_dir": str(pcs.data)}), encoding="utf-8")
    folder = pcs.base / "exchange"
    folder.mkdir(mode=0o700)

    def cli(cfg, verb, *args, save=None, fail=False, ru=False):
        path = cfg.config_path if cfg else server
        cmd = ["--config", str(path), "mesh", "link", verb, "home", *map(str, args)]
        if save is not None:
            cmd += ["--out", str(folder / save)]
        cmd += ["--lang", "ru"] if ru else ["--json"]
        result = main(cmd)
        streams = capsys.readouterr()
        assert result == int(fail), streams.err
        assert not any(
            w in streams.out + streams.err
            for w in (
                "acpc_",
                "Authorization",
                "private-key",
                "ciphertext",
                '"signature"',
                "material",
                "proof",
            )
        )
        assert not re.search(r"[0-9a-f]{64,}", streams.out + streams.err)
        if fail:
            assert not streams.out
            return streams.err
        if ru:
            return streams.out
        return json.loads(streams.out)

    return folder, cli


def test_protected_link_files_only_activate_after_two_local_decisions(pcs, commands):
    p = pcs
    folder, cli = commands
    pc, relay = p.desk, p.mini
    a, b = p.client, p.relay
    for cfg, other, role in ((pc, b, "client"), (relay, a, "relay")):
        decision = cli(cfg, "agree", other, "--as", role, save=role)
        assert decision == {"state": "agreed", "client": a, "relay": b}
    assert cli(pc, "seal", folder / "relay", save="box")["state"] == "sent"
    assert cli(None, "forward", folder / "box", save="ticket")["state"] == "forwarded"
    cli(None, "export", a, "--to", b, save="owner-copy")
    assert (folder / "owner-copy").read_bytes() == (folder / "ticket").read_bytes()
    assert cli(relay, "receive", folder / "ticket", save="receipt")["state"] == "received"
    cli(relay, "export", a, save="ack-copy")
    assert (folder / "ack-copy").read_bytes() == (folder / "receipt").read_bytes()
    assert cli(None, "confirm", folder / "ack-copy", save="final")["state"] == "confirmed"
    final = g.decode((folder / "final").read_bytes(), link.Confirmation)
    for cfg, other in ((pc, b), (relay, a)):
        assert cli(cfg, "apply", folder / "final")["state"] == "ready"
        assert cli(cfg, "status", other)["state"] == "ready"
    assert "поиск" in cli(pc, "status", b, ru=True).lower()
    assert "не включён" in cli(relay, "status", a, ru=True)
    secret = records(location(pc))[0][1]
    assert secret == records(location(relay))[0][1]
    assert records(p.data) == [("confirmed", None)]
    for f in folder.iterdir():
        assert secret not in f.read_bytes() and secret.hex().encode() not in f.read_bytes()
    assert final.receipt.body.scope.code == p.grant.offer.code
    assert cli(pc, "revoke", b)["state"] == "revoked"
    assert cli(pc, "apply", folder / "final", fail=True)
    assert cli(pc, "export", b, save="late", fail=True)
    assert not (folder / "late").exists()


def test_link_commands_preserve_decisions_on_local_file_or_direction_errors(pcs, commands):
    p = pcs
    folder, cli = commands
    target = folder / "occupied"
    target.touch(mode=0o600)
    target.write_bytes(b"private-key")
    assert cli(p.desk, "agree", p.relay, "--as", "relay", save="bad", fail=True)
    assert not (folder / "bad").exists()
    assert cli(p.desk, "agree", p.relay, "--as", "client", save="occupied", fail=True)
    assert target.read_bytes() == b"private-key"
    cli(p.desk, "agree", p.relay, "--as", "client", save="desk")
    assert cli(p.desk, "seal", target, save="box", fail=True)
    assert cli(p.desk, "seal", folder / "desk", save="box", fail=True)
    assert not (folder / "box").exists()
    assert cli(p.desk, "status", p.relay)["state"] == "agreed"
    assert cli(None, "forward", folder / "desk", save="forward", fail=True)
    assert not (folder / "forward").exists()
    p.clock[0] += 1800
    assert cli(p.desk, "export", p.relay, save="too-late", fail=True)
    assert not (folder / "too-late").exists()


def test_conflicting_directions_do_not_consume_the_consent(pcs, commands, capsys):
    folder, cli = commands
    with pytest.raises(SystemExit) as failure:
        cli(pcs.desk, "agree", pcs.relay, "--as", "relay", "--as", "client", save="attempt")
    assert failure.value.code == 2
    assert "only once" in capsys.readouterr().err
    assert not (folder / "attempt").exists()
    assert cli(pcs.desk, "agree", pcs.relay, "--as", "client", save="good")["state"] == "agreed"


@pytest.mark.parametrize(
    "line",
    [
        "link agree home other --as relay --as client --out file",
        "link agree home other --as relay --out first --out second",
        "link export home a --to b --to c --out file",
        "group accept file --roles worker --roles relay --compare code --out response",
        "group accept file --roles worker --compare no --compare yes --out response",
        "group accept file --roles worker --compare yes --ttl 30 --ttl 3600 --out response",
        "group invite home --member f worker --member b relay --ttl 1 --ttl 300 --out file",
        "group export home --out first --out second",
    ],
)
def test_one_time_choices_must_be_unambiguous(line, capsys):
    from acp_gateway.cli.main import _build_parser

    parser = _build_parser()
    with pytest.raises(SystemExit) as failure:
        parser.parse_args(["mesh", *line.split()])
    assert failure.value.code == 2 and "only once" in capsys.readouterr().err
