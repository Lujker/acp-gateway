"""Validate URL and credential boundaries without networking."""

import os
from contextlib import closing

import pytest

from acp_gateway.connectors.control import (
    normalize_pin,
    read_credential,
    validate_connect_path,
    validate_url,
)
from acp_gateway.storage import Store


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/connect",
        "wss://user:secret@localhost/connect",
        "wss://localhost/connect?token=x",
        "wss://localhost/connect#fragment",
        "wss://localhost/../connect",
        "ws://localhost/connect\n",
        "wss:///connect",
        "wss://localhost:bad/connect",
        "wss://localhost:0/connect",
        "wss://localhost:65536/connect",
    ],
)
def test_unsafe_urls_rejected_without_echo(url):
    with pytest.raises(ValueError) as error:
        validate_url(url)
    assert url not in str(error.value)


def test_normalize_pin_and_url():
    assert validate_url("wss://localhost:8766/connect").port == 8766
    assert normalize_pin("ab" * 32) == ":".join(["AB"] * 32)
    with pytest.raises(ValueError):
        normalize_pin("wrong")


@pytest.mark.parametrize(
    "url",
    [
        "ws://192.0.2.1:8766/connect",
        "ws://127.0.0.1:8766",
        "ws://[::1]:8766/gateway/connect",
        "wss://dispatcher.example/gateway/connect",
        "wss://dispatcher.example/",
    ],
)
def test_ip_domain_root_and_proxy_subpath_urls_are_supported(url):
    assert validate_url(url).hostname


@pytest.mark.parametrize(
    "path",
    [
        "relative",
        "/../connect",
        "/./connect",
        "//connect",
        "/connect?token=x",
        "/connect#fragment",
        "/connect%2fother",
        "/connect\n",
    ],
)
def test_invalid_listener_paths_are_rejected(path):
    with pytest.raises(ValueError):
        validate_connect_path(path)


def test_credential_reader_accepts_issued_key_and_rejects_directory(tmp_path):
    with closing(Store.open(":memory:")) as store:
        key = tmp_path / "key"
        store.computers.issue("work", key, display_name="Work")
        assert store.computers.authenticate("work", read_credential(key))
    with pytest.raises((ValueError, OSError)):
        read_credential(tmp_path)


# Native Windows ACLs and junctions are covered in test_windows_credential_acl.py.
@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits, O_NOFOLLOW and FIFOs")
def test_posix_credential_reader_rejects_public_file_symlink_and_fifo(tmp_path):
    with closing(Store.open(":memory:")) as store:
        key = tmp_path / "key"
        store.computers.issue("work", key, display_name="Work")
    key.chmod(0o644)
    with pytest.raises(ValueError, match="private permissions"):
        read_credential(key)
    key.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(OSError):
        read_credential(link)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(ValueError, match="regular file"):
        read_credential(fifo)


def test_credential_reader_does_not_echo_undecodable_content(tmp_path):
    key = tmp_path / "key"
    key.write_bytes(b"acpc_\xd0\x9f")
    key.chmod(0o600)
    with pytest.raises(ValueError, match=r"^invalid computer credential file$"):
        read_credential(key)
