"""Verify the documented topology as a whole, including both enrollment modes."""

import re
import shlex
from pathlib import Path

import pytest
import yaml

from acp_gateway.cli.main import _build_parser
from acp_gateway.config import Settings

GUIDES = Path(__file__).resolve().parents[2] / "docs" / "setup"


def topology(source, *, first_pair):
    examples = re.findall(r"```yaml\n(.*?)```", source, re.S)
    if first_pair:
        examples = [block.replace("# leaf_id:", "leaf_id:") for block in examples]
    return [Settings.model_validate(yaml.safe_load(t)).connector.mesh for t in examples]


@pytest.mark.parametrize("suffix", ["", ".ru"])
@pytest.mark.parametrize("first_pair", [True, False])
def test_mesh_guide_routes_and_commands(suffix, first_pair):
    source = (GUIDES / f"mesh{suffix}.md").read_text(encoding="utf-8")
    initial, mini, home, office, edge = topology(source, first_pair=first_pair)
    dedicated = topology(source.replace("# relay_only:", "relay_only:"), first_pair=first_pair)[1]
    assert dedicated.relay_only and not mini.relay_only and dedicated.listen == mini.listen
    monitored = topology(
        source.replace("# probe_interval_seconds:", "probe_interval_seconds:").replace(
            "# report_health:", "report_health:"
        ),
        first_pair=first_pair,
    )[2]
    assert monitored.report_health and monitored.probe_interval_seconds == 120
    measured = topology(
        source.replace("# probe_interval_seconds:", "probe_interval_seconds:").replace(
            "# route_selection:", "route_selection:"
        ),
        first_pair=first_pair,
    )[2]
    assert measured.route_selection == "quality" and monitored.route_selection == "configured"
    assert measured.routes("home") == home.routes("home")
    assert not home.report_health and home.probe_interval_seconds == 0
    computer = "pc_generated" if first_pair else "home"
    for leaf in [initial, home]:
        assert leaf.local_node(computer) == "home"
    assert initial.routes("home") == (("home", "mini"),)
    assert initial.paths == mini.paths and initial.peers["mini"].port == mini.listen.port
    assert home.routes("home") == (("home", "mini"), ("home", "office", "edge"))
    assert office.routes("office") == (("office", "edge"),)
    config = {"home": home, "mini": mini, "office": office, "edge": edge}
    for node, mesh in config.items():
        incoming, outgoing = mesh.neighbors(node)
        assert bool(mesh.listen) == bool(incoming)
        for peer in outgoing:
            assert mesh.peers[peer].port == config[peer].listen.port
            assert node in config[peer].neighbors(peer)[0]
        for path in mesh.paths:
            for peer in path:
                assert path in config[peer].paths

    parser = _build_parser()
    commands = [
        parser.parse_args(shlex.split(line)) for line in re.findall(r"^acpgw (.+)$", source, re.M)
    ]
    assert {cmd.command for cmd in commands} >= {"mesh", "inbox", "devices", "connect"}
    assert {cmd.mesh_action for cmd in commands if cmd.command == "mesh"} == {
        "init",
        "show",
        "trust",
        "check",
    }
    (probe,) = [cmd for cmd in commands if getattr(cmd, "probe", None) is not None]
    assert home.routes("home")[probe.probe - 1] == ("home", "office", "edge")
    assert probe.dispatcher_url is None
    for url in re.findall(r"\]\(([^)]+)\)", source):
        if url.startswith("#"):
            anchors = {
                "-".join(title.casefold().split())
                for title in re.findall(r"^#{1,6} (.+)$", source, re.M)
            }
            assert url[1:] in anchors, url
        elif not url.startswith("https:"):
            target = GUIDES / url.split("#")[0]
            assert target.is_file(), url
            if target.suffix == ".png":
                assert target.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_discovery_guide_validates_both_ends_and_offline_actions(suffix):
    source = (GUIDES / f"mesh-lan{suffix}.md").read_text(encoding="utf-8")
    home, mini = topology(source, first_pair=False)
    assert home.paths == mini.paths == (("home", "mini"),)
    assert home.lan_peers("home") == {"mini"} and mini.lan_peers("mini") == {"home"}
    assert home.peers["mini"].port == mini.listen.port == 8768
    assert min(adapter.cost for adapter in home.lan_interfaces) == 0
    assert str(mini.lan_interfaces[0].network) == "192.168.10.0/24"
    parser = _build_parser()
    commands = [
        parser.parse_args(shlex.split(line)) for line in re.findall(r"^acpgw (.+)$", source, re.M)
    ]
    assert [c.mesh_action for c in commands] == [
        "interfaces",
        "lan-key",
        "lan-key",
        "check",
        "check",
        "lan-key",
    ]
    _, generate, receive, check, manual, revoke = commands
    assert not generate.from_file and not generate.revoke and generate.computer_id == "mini"
    assert receive.from_file.name == "lan-mini.key" and receive.computer_id == "home"
    assert check.probe is None and manual.probe == 1 and revoke.revoke
    assert "239.255.87.68" in source and "52" in source and "401" in source
    for target in re.findall(r"\]\(([^)]+)\)", source):
        assert (GUIDES / target).is_file()
