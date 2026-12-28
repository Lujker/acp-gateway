"""Dispatcher ingress, desktop routing names and physical identity are independent."""

import json
import socket

import pytest
from pydantic import ValidationError

from acp_gateway.cli.main import main
from acp_gateway.config import Settings
from acp_gateway.connectors.addresses import (
    AddressBook,
    client_endpoint,
    public_endpoint,
)

ALIASES = {"Home.Example.Org": "home", "work.example.org": "work"}


@pytest.mark.parametrize(
    ("supplied", "expected"),
    [
        ("Gw.Example.org", "wss://gw.example.org/desk/connect"),
        ("gw.example.org:8443", "wss://gw.example.org:8443/desk/connect"),
        ("wss://gw.example.org/proxy", "wss://gw.example.org/proxy"),
        ("wss://gw.example.org/", "wss://gw.example.org/"),
        ("wss://192.0.2.1:8766", "wss://192.0.2.1:8766/desk/connect"),
        ("[2001:0db8::1]:8443", "wss://[2001:db8::1]:8443/desk/connect"),
    ],
)
def test_public_wss_plan_is_separate_from_private_listener(supplied, expected):
    cfg = Settings(
        connector={"enabled": True, "connect_path": "/desk/connect", "public_url": supplied}
    )
    assert cfg.connector.public_url == expected
    assert cfg.gateway.host == cfg.connector.host == "127.0.0.1"
    assert cfg.gateway.port == 8765 and cfg.connector.port == 8766
    assert cfg.connector.connect_path == "/desk/connect"


@pytest.mark.parametrize(
    "value",
    [
        "ws://example.org/",
        "https://gw.example.org",
        "//domain.tld",
        "wss://a@b.c/",
        "wss://example.org?",
        "wss://example.org#",
        "wss://bad.host:/",
        "wss://bad.host:0/",
        "wss://example.org:443@outside.org/x",
        "wss://host.tld/%2e%2e",
        "wss://host.tld/../connect",
        "wss://bad..example",
        "bad-.example",
        "wss://127.1",
        "wss://0127.0.0.1",
        "wss://[::1]other",
        "wss://[::1%25lo]",
        "wss://bad.org\\path",
        "wss://bad.org\t",
        "\0wss://test.org",
        "host.tld\n",
        "wss://[::1]:88888",
        "a" * 64 + ".org",
        "wss://127.0.0.1/?secret=hidden",
    ],
)
def test_reject_ambiguous_or_insecure_external_name(value):
    with pytest.raises(ValueError) as error:
        public_endpoint(value, "/connect")
    assert value not in str(error.value)
    with pytest.raises(ValidationError) as error:
        Settings(connector={"public_url": value})
    assert "secret=hidden" not in str(error.value)


def test_bare_domain_for_saved_launch_uses_wss_without_changing_old_root_or_plain_ws():
    assert client_endpoint("Dispatcher.Example") == "wss://dispatcher.example/connect"
    assert client_endpoint("gw.example:8443/team") == "wss://gw.example:8443/team"
    assert client_endpoint("wss://dispatcher.example") == "wss://dispatcher.example"
    assert client_endpoint("ws://127.0.0.1:8766") == "ws://127.0.0.1:8766"
    with pytest.raises(ValueError):
        client_endpoint("user:pw@wrong.tld")


@pytest.mark.parametrize(
    "mapping",
    [
        {"home": "other"},
        {"192.0.2.1": "home"},
        {"host.example": "home.example"},
        {"*.example": "work"},
        {"pc..office": "home"},
        {"pc.local": "Home"},
        {"pc.example": "home", "PC.EXAMPLE": "work"},
        {"name.example": "foo/bar"},
        {"x.example:9000": "home"},
        {"pc.example\n": "home"},
        {"pc.local": ""},
        {"pc.example": None},
        {"a.b": "x", "a.b.": "y"},
    ],
)
def test_invalid_or_ambiguous_alias_is_rejected(mapping):
    with pytest.raises(ValidationError):
        Settings(connector={"aliases": mapping})


def test_address_book_is_a_snapshot_and_never_uses_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("unexpected DNS"))
    aliases = dict(ALIASES)
    book = AddressBook(aliases)
    aliases["Home.Example.Org"] = "work"
    assert book.computer("HOME.example.org") == "home"
    assert book.computer("home") == "home"
    assert book.agent("Home.Example.org/codex") == "home/codex"
    assert book.agent("work/codex") == "work/codex"
    assert book.agent("codex") == "codex"
    assert book.names("home") == ["home.example.org"]
    for invalid in ("other.example.org", "home.example.org/path", "HOME", "127.0.0.1"):
        with pytest.raises(ValueError):
            book.computer(invalid)
    for invalid in ("work.example.org", "work.example.org/x/y", "work.example.org/INVALID"):
        with pytest.raises(ValueError):
            book.agent(invalid)


def test_read_only_offline_plan_and_config_check(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("unexpected DNS"))
    config = tmp_path / "config.yaml"
    contents = (
        "connector:\n  enabled: true\n  connect_path: /inner\n"
        "  public_url: gw.example.org/outer\n  aliases:\n    Desk.Example.org: desk\n"
        "pairing:\n  enabled: true\n"
    )
    config.write_text(contents, encoding="utf-8")
    args = ["--config", str(config)]
    assert main([*args, "addresses", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["public_url"] == "wss://gw.example.org/outer"
    assert plan["pairing_url"] == "wss://gw.example.org/outer/pair"
    assert plan["listen"] == "ws://127.0.0.1:8766/inner"
    assert plan["pairing_path"] == "/inner/pair"
    assert plan["aliases"] == {"desk.example.org": "desk"}
    assert "8765" not in json.dumps(plan)
    assert main([*args, "config", "check"]) == 0
    out = capsys.readouterr().out
    assert "wss://gw.example.org/outer" in out and "desk.example.org" in out
    assert config.read_text(encoding="utf-8") == contents
    assert not (tmp_path / "setup.json").exists()


def test_no_advertised_pairing_when_unconfigured(tmp_path, capsys):
    config = tmp_path / "config.yaml"
    config.write_text("connector: {enabled: true}\npairing: {enabled: false}\n", encoding="utf-8")
    assert main(["--config", str(config), "addresses", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["public_url"] is plan["pairing_url"] is plan["pairing_path"] is None
