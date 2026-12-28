"""The local client file is a capability. Never turn its contents into an arbitrary URL."""

import json
import os

import pytest

from acp_gateway.cli.device_file import client_base_url, export_device, load_device

TOKEN = "acpgw_d1_" + "a" * 24 + "_" + "b" * 43


@pytest.fixture
def credential(tmp_path):
    if os.name == "posix":
        tmp_path.chmod(0o700)
    return tmp_path / "device.json"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("::1", "[::1]"),
        ("[::1]", "[::1]"),
        ("localhost", "127.0.0.1"),
    ],
)
def test_create_once_and_read_only_local_device(credential, host, expected):
    export_device(credential, host, 8765, TOKEN)
    assert load_device(credential) == (f"http://{expected}:8765", TOKEN)
    if os.name == "posix":
        assert credential.stat().st_mode & 0o777 == 0o600
    before = credential.read_bytes()
    with pytest.raises(FileExistsError):
        export_device(credential, host, 1234, TOKEN)
    assert credential.read_bytes() == before


@pytest.mark.parametrize(
    "host",
    [
        "x.local",
        "127.0.0.1@outside",
        "//localhost",
        "::1%outside",
        "[[::1]]",
        "[127.0.0.1]",
        "127.0.0.1\n",
        "http://localhost",
        "0.0.0.0",  # noqa: S104 - invalid input, no listener
        None,
    ],
)
def test_reject_remote_host_or_url(host):
    with pytest.raises(ValueError):
        client_base_url(host, 8765)


@pytest.mark.parametrize("port", [True, 0, 65536, "80"])
def test_validate_port(port):
    with pytest.raises(ValueError):
        client_base_url("127.0.0.1", port)


@pytest.mark.parametrize(
    "update",
    [
        {"version": True},
        {"extra": "test"},
        {"version": 2},
        {"token": "owner"},
        {"host": "remote.example"},
        {"token": TOKEN + "\n"},
    ],
)
def test_reject_ambiguous_format_without_echoing_credential(credential, update):
    export_device(credential, "localhost", 8765, TOKEN)
    obj = json.loads(credential.read_bytes())
    credential.write_text(json.dumps(obj | update), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_device(credential)
    assert TOKEN not in str(error.value)


def test_failed_export_does_not_leave_a_file(credential, monkeypatch):
    def fail(_fd):
        raise OSError("disk")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        export_device(credential, "127.0.0.1", 8765, TOKEN)
    assert not credential.exists()


def test_refuse_an_oversized_file(credential):
    export_device(credential, "localhost", 8765, TOKEN)
    with credential.open("ab") as stream:
        stream.write(b" " * 9000)
    with pytest.raises(ValueError):
        load_device(credential)


@pytest.mark.skipif(os.name != "posix", reason="POSIX filesystem semantics")
def test_no_shared_directory_or_file_link_or_pipe(credential):
    credential.parent.chmod(0o755)
    with pytest.raises(ValueError):
        export_device(credential, "localhost", 8765, TOKEN)
    assert not credential.exists()
    credential.parent.chmod(0o700)
    export_device(credential, "localhost", 8765, TOKEN)
    credential.chmod(0o640)
    with pytest.raises(ValueError):
        load_device(credential)
    credential.chmod(0o600)
    second = credential.with_suffix(".other")
    second.hardlink_to(credential)
    with pytest.raises(ValueError):
        load_device(credential)
    second.unlink()
    second.symlink_to(credential)
    with pytest.raises((ValueError, OSError)):
        load_device(second)
    fifo = credential.with_suffix(".pipe")
    os.mkfifo(fifo)
    with pytest.raises(ValueError):
        load_device(fifo)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_windows_verifies_created_file_before_secret_write(credential, monkeypatch):
    from acp_gateway import windows_acl

    def reject(files, *, directories, purpose):
        if credential in files:
            assert credential.read_bytes() == b""
            raise ValueError("private ACL")

    monkeypatch.setattr(windows_acl, "check_private_paths", reject)
    with pytest.raises(ValueError, match="private ACL"):
        export_device(credential, "localhost", 8765, TOKEN)
    assert not credential.exists()
