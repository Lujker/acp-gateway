"""Local trust and explicit peer paths. No network or user files."""

import os
from pathlib import Path

import pytest

from acp_gateway.config import Settings


def mesh(**overrides):
    args = {"paths": [["work", "mini"]], "peers": {"mini": {"host": "Mini.Example.org"}}}
    return Settings(connector={"mesh": {**args, **overrides}}).connector.mesh


def test_routes_default_off_and_one_peer():
    assert Settings().connector.mesh is None
    data = mesh()
    assert data.peers["mini"].host == "mini.example.org"
    assert data.peers["mini"].port == 8768
    assert data.routes("work") == (("work", "mini"),)
    assert data.listen is None
    with pytest.raises(ValueError):
        data.routes("owner")


@pytest.mark.parametrize(
    "fields",
    [
        {"paths": []},
        {"paths": [["work"]]},
        {"paths": [["work", "work"]]},
        {"paths": [["work", "mini", "work"]]},
        {"paths": [["work", "mini", "hub", "pc", "office"]]},
        {"paths": [["work", "mini"], ["work", "mini"]]},
        {"paths": [["work", "MINI"]]},
        {"paths": [["work", "../../mini"]]},
        {"peers": {"mini": {"host": "hello.invalid:23"}}},
        {"peers": {"mini": {"host": "other@mini.example.org"}}},
        {"peers": {"mini": {"host": "10.12.0.5", "port": True}}},
        {"peers": {"mini": {"host": "192.168.3.8", "port": 0}}},
        {"peers": {"mini": {"host": "0.0.0.0"}}},  # noqa: S104 (reject wildcard)
        {"peers": {"mini": {"host": "::ffff:0.0.0.0"}}},
        {"peers": {"mini": {"host": "224.0.0.10"}}},
        {"peers": {"mini": {"host": "::1", "target": "somewhere"}}},
        {"listen": {"host": "::"}},
        {"listen": {"host": "office.example.org"}},
        {"listen": {"host": "0.0.0.0"}},  # noqa: S104 (reject wildcard)
        {"listen": {"host": "127.0.0.1", "port": 65536}},
        {"listen": {"host": "127.0.0.1", "max_connections": 0}},
        {"paths": [["work", "mini"]], "extra": True},
    ],
)
def test_bad_mesh(fields):
    with pytest.raises(ValueError):
        mesh(**fields)


def test_same_paths_must_be_explicit_at_each_hop_and_prefer_shorter():
    paths = [["work", "entry", "exit"], ["work", "mini"], ["work", "other"]]
    data = mesh(
        paths=paths,
        peers={
            k: {"host": v}
            for k, v in (("entry", "::1"), ("other", "192.0.2.3"), ("mini", "box.lan"))
        },
    )
    assert data.routes("work") == (("work", "mini"), ("work", "other"), ("work", "entry", "exit"))
    incoming = mesh(
        paths=[paths[0]], listen={"host": "127.0.0.1"}, peers={"exit": {"host": "exit.example.org"}}
    )
    assert incoming.routes("entry") == ()
    assert incoming.neighbors("entry") == ({"work"}, {"exit"})
    with pytest.raises(ValueError):
        data.routes("exit")
    with pytest.raises(ValueError):
        mesh(peers={}).routes("work")
    with pytest.raises(ValueError):
        mesh(peers={}, listen={"host": "127.0.0.1"}).routes("work")
    with pytest.raises(ValueError):
        mesh(peers={}).routes("mini")
    with pytest.raises(ValueError):
        mesh(paths=[["work", "mini"], ["some", "other"]]).routes("work")


def test_keypair_import_and_exact_peer_id(tmp_path):
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    work = MeshIdentity(tmp_path / "work")
    mini = MeshIdentity(tmp_path / "mini")
    w = work.initialize("work")
    m = mini.initialize("mini")
    assert w.computer == "work" and m.fingerprint != w.fingerprint
    assert b"PRIVATE" not in w.pem and work.public_path.read_bytes() == w.pem
    assert work.current().fingerprint == w.fingerprint
    with pytest.raises(ValueError):
        work.initialize("another")
    assert work.current().fingerprint == w.fingerprint
    for invalid in ("", "a" * 65, ".bad", "x/../../file"):
        with pytest.raises(ValueError):
            MeshIdentity(tmp_path / "bad").initialize(invalid)
    with pytest.raises(ValueError):
        work.trust("work", work.public_path, w.fingerprint)
    with pytest.raises(ValueError):
        work.trust("other", mini.public_path, m.fingerprint)
    with pytest.raises(ValueError):
        work.trust("mini", mini.public_path, w.fingerprint)
    with pytest.raises(ValueError):
        work.trust("mini", mini.key_path, m.fingerprint)
    work.trust("mini", mini.public_path, m.fingerprint.lower().replace(":", ""))
    assert work.peer("mini").pem == m.pem
    with pytest.raises(ValueError):
        work.trust("mini", mini.public_path, m.fingerprint)
    with pytest.raises(ValueError):
        work.peer("../mini")
    with pytest.raises(ValueError):
        work.contexts("home", set(), {"mini"})
    with pytest.raises(ValueError):
        work.contexts("work", set(), {"missing"})
    assert work.contexts("work", set(), {"mini"}).server is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX owner modes")
def test_private_mesh_key_and_protected_store(tmp_path):
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    own = MeshIdentity(tmp_path / "my")
    own.initialize("node")
    key = own.key_path
    assert not key.stat().st_mode & 0o077
    key.chmod(0o644)
    with pytest.raises(ValueError):
        own.contexts("node", set(), set())
    key.chmod(0o600)
    key.parent.chmod(0o755)
    with pytest.raises(ValueError):
        own.current()
    key.parent.chmod(0o700)
    elsewhere = tmp_path / "elsewhere"
    key.rename(elsewhere)
    key.symlink_to(elsewhere)
    with pytest.raises(ValueError):
        own.contexts("node", set(), set())


def test_mesh_cli_is_offline_and_never_prints_key(tmp_path, capsys):
    from acp_gateway.cli.main import main

    path = tmp_path / "config.yaml"
    data = tmp_path / "store"
    path.write_text(f"data_dir: '{data}'\n")

    def cli(*args):
        return main(["--config", str(path), "mesh", *map(str, args)])

    assert cli("init", "work") == 0
    output = capsys.readouterr().out
    assert "work" in output and "SHA-256" in output and "PRIVATE" not in output
    assert cli("show") == 0
    assert "work" in capsys.readouterr().out
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    other = MeshIdentity(tmp_path / "mini")
    m = other.initialize("mini")
    assert cli("trust", "mini", other.public_path, "--fingerprint", m.fingerprint) == 0
    assert cli("init", "work") != 0
    path.write_text(
        f"data_dir: '{data}'\nconnector:\n  mesh:\n"
        "    peers:\n      mini: {host: 'mini.example.org'}\n"
        "    paths: [[work, mini]]\n"
    )
    assert cli("check", "--dispatcher-url", "wss://desk.example.org/connect") == 0
    captured = capsys.readouterr()
    assert "work -> mini" in captured.out
    assert "PRIVATE" not in captured.out + captured.err
    assert cli("check", "--dispatcher-url", "ws://desk.example.org/connect") != 0
    assert Path(data, "mesh").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX writable parent")
def test_reject_unsafe_data_directory_before_writing_keys(tmp_path):
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    directory = tmp_path / "shared"
    directory.mkdir()
    directory.chmod(0o777)
    own = MeshIdentity(directory)
    with pytest.raises(ValueError):
        own.initialize("work")
    assert not own.root.exists()
    directory.chmod(0o700)
    alias = tmp_path / "link"
    alias.symlink_to(directory, target_is_directory=True)
    with pytest.raises(ValueError):
        MeshIdentity(alias).initialize("work")
    own.initialize("work")
    directory.chmod(0o770)
    with pytest.raises(ValueError):
        own.current()
    directory.chmod(0o700)
    own.current()


def test_expired_peer_cannot_be_loaded_even_with_the_matching_digest(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    import acp_gateway.connectors.mesh_identity as identity

    left = identity.MeshIdentity(tmp_path / "left")
    right = identity.MeshIdentity(tmp_path / "right")
    peer = right.initialize("right")
    left.initialize("left")
    left.trust("right", right.public_path, peer.fingerprint)

    class Future(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return datetime.now(tz) + timedelta(days=367)

    monkeypatch.setattr(identity, "datetime", Future)
    with pytest.raises(ValueError, match="expired"):
        left.peer("right")
    with pytest.raises(ValueError, match="expired"):
        left.contexts("left", {"right"}, set())


def test_identity_conflict_does_not_replace_an_existing_certificate(tmp_path):
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    active = MeshIdentity(tmp_path / "store")
    previous = active.initialize("work")
    active.key_path.unlink()
    with pytest.raises(ValueError):
        active.initialize("other")
    assert active.public_path.read_bytes() == previous.pem and not active.key_path.exists()
