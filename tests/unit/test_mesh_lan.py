"""Local discovery never enrolls a neighbor or authorizes a path."""

import ipaddress
import json
import os
from types import SimpleNamespace

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors.mesh_config import MeshSettings
from fakes.mesh import Identities

ADAPTERS = [{"name": "wifi"}, {"name": "usb", "cost": 10}]
DISCOVER = {"discovery": "lan"}


def origin(**overrides):
    options = dict(paths=[["pc", "mini"]], peers={"mini": DISCOVER}, lan_interfaces=ADAPTERS)
    return MeshSettings(**{**options, **overrides})


def test_separate_consent_for_interfaces_paths_and_listener():
    static = MeshSettings(paths=[["pc", "mini"]], peers={"mini": {"host": "mini.local"}})
    assert not static.lan_interfaces and not static.lan_peers("pc")
    cfg = origin()
    assert cfg.peers["mini"].port == 8768
    assert cfg.lan_peers("pc") == {"mini"}
    relay = MeshSettings(paths=cfg.paths, listen=DISCOVER, lan_interfaces=ADAPTERS)
    assert relay.lan_peers("mini") == {"pc"}
    assert relay.listen.max_connections == 16
    mixed = origin(
        paths=[["pc", "mini"], ["pc", "exit"]],
        peers={"mini": DISCOVER, "exit": {"host": "exit.example.org"}},
    )
    assert mixed.lan_peers("pc") == {"mini"}
    assert len(mixed.routes("pc")) == 2
    with pytest.raises(ValueError):
        origin(paths=[["pc", "mini", "pc"]])
    with pytest.raises(ValueError):
        origin(paths=[["pc", "other"]]).routes("pc")


@pytest.mark.parametrize(
    "bad",
    [
        {"lan_interfaces": []},
        {"lan_interfaces": [{"name": "wifi"}, {"name": "wifi", "cost": 1}]},
        {"lan_interfaces": [{"name": str(i)} for i in range(5)]},
        {"lan_interfaces": [{"name": "wifi\n"}]},
        {"lan_interfaces": [{"name": "*"}]},
        {"lan_interfaces": [{"name": "wifi", "cost": True}]},
        {"lan_interfaces": [{"name": "wifi", "cost": -1}]},
        {"lan_interfaces": [{"name": "wifi", "network": "0.0.0.0/0"}]},
        {"lan_interfaces": [{"name": "wifi", "network": "192.168.10.1/24"}]},
        {"peers": {"mini": {"host": "example.org"}}},
        {"peers": {"mini": {"discovery": "lan", "host": "10.0.0.1"}}},
        {"peers": {"mini": {"discovery": "auto"}}},
        {"peers": {"mini": {"discovery": "lan", "port": True}}},
        {"peers": {"mini": {"discovery": "lan", "port": 0}}},
    ],
)
def test_dynamic_scope_cannot_be_implicit_or_open_ended(bad):
    with pytest.raises(ValueError):
        origin(**bad)


def adapter(name, *addresses):
    ips = []
    for address in addresses:
        a = ipaddress.ip_interface(address)
        ips.append(
            SimpleNamespace(
                ip=str(a.ip), network_prefix=a.network.prefixlen, is_IPv4=a.version == 4
            )
        )
    return SimpleNamespace(name=name, ips=ips)


def test_interface_selection_recomputes_after_dhcp_and_rejects_ambiguous_networks():
    from acp_gateway.connectors.mesh_lan_links import select_links

    cfg = origin(
        lan_interfaces=[{"name": "wifi", "network": "192.168.42.0/24"}, {"name": "usb", "cost": 10}]
    )

    def choose(*cards):
        return [(link.host, link.cost) for link in select_links(cfg.lan_interfaces, cards)]

    usb = adapter("usb", "169.254.10.15/16")
    wifi = adapter("wifi", "192.168.42.5/24", "2001:db8::1/64")
    assert choose(usb, wifi) == [("192.168.42.5", 0), ("169.254.10.15", 10)]
    assert choose(usb, adapter("wifi", "192.168.42.6/24"))[0] == ("192.168.42.6", 0)
    assert choose(adapter("wifi", "192.168.43.5/24")) == []
    assert choose(adapter("wifi", "192.168.42.5/16")) == []
    assert choose(wifi, adapter("other", "192.168.42.8/24")) == []
    assert choose(wifi, adapter("wifi", "192.168.42.8/24")) == []
    assert choose(adapter("other", "192.168.42.5/24")) == []
    assert choose(usb, adapter("wifi", "192.168.42.3/24", "192.168.42.4/24")) == [
        ("169.254.10.15", 10)
    ]
    assert choose() == []


def test_restrict_addresses_to_local_unicast():
    from acp_gateway.connectors.mesh_lan_links import select_links

    cfg = origin()
    for addr in [
        "127.0.0.1/8",
        "8.8.8.8/24",
        "100.65.1.1/24",
        "0.0.0.0/0",
        "224.0.0.1/24",
        "192.168.0.0/24",
        "192.168.0.255/24",
        "10.0.2.3/32",
        "2001:db8::1/64",
    ]:
        assert not select_links(cfg.lan_interfaces, [adapter("wifi", addr)])
    (link,) = select_links(cfg.lan_interfaces, [adapter("wifi", "192.168.33.4/24")])
    assert link.allows("192.168.33.3")
    for addr in (
        "192.168.33.4",
        "192.168.33.0",
        "192.168.33.255",
        "192.168.32.3",
        "localhost",
        "::ffff:192.168.33.3",
        "224.0.0.251",
    ):
        assert not link.allows(addr)


@pytest.fixture(scope="module")
def enrolled(tmp_path_factory):
    base = tmp_path_factory.mktemp("discovery")
    fleet = Identities(base, [("pc", "mini"), ("pc", "exit")])
    return fleet.stores


def test_enrollment_secrets_require_pins_and_cannot_be_overwritten_or_reused(enrolled, tmp_path):
    from acp_gateway.connectors.mesh_lan_keys import install, load, revoke

    pc, mini, exit_node = [enrolled[k] for k in ("pc", "mini", "exit")]
    with pytest.raises(ValueError):
        install(pc, "stranger")
    with pytest.raises(ValueError):
        install(pc, "../../other")
    with pytest.raises(ValueError):
        install(pc, "pc")
    path = install(pc, "mini")
    original = path.read_bytes()
    assert len(original) < 256 and pc.key_path.read_bytes() not in original
    with pytest.raises(ValueError):
        install(pc, "mini")
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        install(exit_node, "pc", source=path)
    with pytest.raises(ValueError):
        install(mini, "pc", source=pc.key_path)
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError):
            install(mini, "pc", source=path)
        path.chmod(0o600)
    second = install(mini, "pc", source=path)
    assert second.read_bytes() == original
    pair = load(pc, "mini")
    assert pair.current() and pair.secret == load(mini, "pc").secret
    assert pair.secret.hex() not in repr(pair) and repr(pair.secret) not in repr(pair)
    revoke(pc, "mini")
    assert not pair.current()
    with pytest.raises(ValueError):
        load(pc, "mini")
    assert pc.peer("mini") and pc.current()
    (tmp_path / "shared").hardlink_to(second)
    with pytest.raises(ValueError):
        load(mini, "pc")
    (tmp_path / "shared").unlink()
    second.write_bytes(original[:10])
    with pytest.raises(ValueError):
        load(mini, "pc")


def test_key_cli_and_passive_interface_listing_are_local(enrolled, capsys, monkeypatch):
    from acp_gateway.connectors import mesh_lan_links
    from acp_gateway.connectors.mesh_lan_keys import load

    pc, peer = enrolled["pc"], enrolled["exit"]

    def cmd(store, *opts):
        config = store.root.parent / "test.yaml"
        config.write_text(json.dumps({"data_dir": str(store.root.parent)}), encoding="utf-8")
        assert main(["--config", str(config), "mesh", *opts]) == 0
        return capsys.readouterr().out

    monkeypatch.setattr(mesh_lan_links, "adapters", lambda: [adapter("office", "192.168.12.3/24")])
    out = cmd(pc, "interfaces")
    assert "office" in out and "192.168.12.3" not in out
    out = cmd(pc, "lan-key", "exit")
    key = pc.root / "lan-exit.key"
    out += cmd(peer, "lan-key", "pc", "--from-file", str(key))
    assert str(key) in out
    pair = load(pc, "exit")
    assert pair.secret.hex() not in out and repr(pair.secret) not in out
    assert pair.secret == load(peer, "pc").secret
    cmd(pc, "lan-key", "exit", "--revoke")
    assert not key.exists() and not pair.current()
    assert pc.peer("exit").computer == "exit"


def test_discovery_cannot_follow_a_certificate_change_after_tls_is_loaded(tmp_path, monkeypatch):
    from acp_gateway.connectors.mesh import MeshNetwork
    from acp_gateway.connectors.mesh_lan_keys import install

    old = Identities(tmp_path / "original", [("pc", "mini")]).stores
    new = Identities(tmp_path / "replacement", [("pc", "mini")]).stores
    pc = old["pc"]
    real = pc.contexts

    def rotate(*args):
        ctx = real(*args)
        (pc.root / "peer-mini.crt").write_bytes(new["mini"].public_path.read_bytes())
        install(pc, "mini")
        return ctx

    monkeypatch.setattr(pc, "contexts", rotate)
    mesh = MeshNetwork(origin(), pc, "pc", "wss://desk.example.org/connect")
    with pytest.raises(ValueError):
        mesh.discovery.require("mini")


def test_loading_discovery_keys_has_a_bounded_private_path_check(tmp_path, monkeypatch):
    from acp_gateway.connectors import mesh_identity, mesh_lan_keys
    from acp_gateway.connectors.mesh import MeshNetwork

    pc = Identities(tmp_path, [("pc", "mini"), ("pc", "entry"), ("pc", "exit")]).stores["pc"]
    for peer in ("mini", "entry", "exit"):
        mesh_lan_keys.install(pc, peer)
    calls = []
    check = mesh_identity._private

    def traced(*args, **kw):
        calls.append(len(args))
        return check(*args, **kw)

    monkeypatch.setattr(mesh_identity, "_private", traced)
    monkeypatch.setattr(mesh_lan_keys, "_private", traced)
    config = origin(
        paths=[["pc", k] for k in ("mini", "entry", "exit")],
        peers={k: DISCOVER for k in ("mini", "entry", "exit")},
    )
    mesh = MeshNetwork(config, pc, "pc", "wss://desk.example.org/connect")
    assert set(mesh.discovery.pairs) == {"mini", "entry", "exit"}
    assert len(calls) <= 2 and max(calls) >= 6
    (pc.root / "lan-entry.key").unlink()
    mesh = MeshNetwork(config, pc, "pc", "wss://desk.example.org/connect")
    assert set(mesh.discovery.pairs) == {"mini", "exit"}


def test_exact_subnets_are_opt_in_and_use_one_passive_snapshot(tmp_path, monkeypatch, capsys):
    from acp_gateway.connectors import mesh_lan_links as lan

    config = tmp_path / "test.yaml"
    config.write_text(json.dumps({"data_dir": str(tmp_path / "data")}), encoding="utf-8")
    cards = [
        adapter("wifi phone", "192.168.10.135/26", "2001:db8::1/64"),
        adapter("off", "8.8.8.4/24"),
        adapter("overlap", "10.0.1.2/16"),
        adapter("bridge", "10.0.1.9/24"),
        adapter("{A-B}", "172.20.251.99/20"),
        adapter("dup", "192.168.91.1/24"),
        adapter("dup", "192.168.92.1/24"),
        adapter("*", "192.168.90.4/24"),
        adapter("bad\nname", "192.168.8.1/24"),
        adapter("many", "192.168.5.1/24", "192.168.6.1/24"),
        adapter("point", "192.168.7.1/31"),
    ]
    snapshots = []
    selections = []
    real = lan.select_links

    def snapshot():
        snapshots.append(True)
        return cards

    def select(rules, observed):
        selections.append(True)
        return real(rules, observed)

    def cli(*options):
        assert main(["--config", str(config), "mesh", "interfaces", *options]) == 0
        return capsys.readouterr().out.splitlines()

    monkeypatch.setattr(lan, "adapters", snapshot)
    monkeypatch.setattr(lan, "select_links", select)
    assert cli() == ["wifi phone", "{A-B}"]
    assert cli("--subnets") == ["wifi phone\t192.168.10.128/26", "{A-B}\t172.20.240.0/20"]
    cards[:] = [adapter("wifi phone", "192.168.100.4/24")]
    assert cli("--subnets") == ["wifi phone\t192.168.100.0/24"]
    cards.clear()
    assert cli("--subnets") == ["No unambiguous private IPv4 LAN interfaces."]
    assert len(snapshots) == len(selections) == 4
