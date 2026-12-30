"""Verify the documented topology as a whole, including both enrollment modes."""

import re
import shlex
from itertools import pairwise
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
    for reason in (
        "inventory-unavailable",
        "no-matching-interface",
        "no-current-pair",
        "tcp-in-use",
        "tcp-denied",
        "tcp-open-failed",
        "udp-in-use",
        "udp-denied",
        "udp-open-failed",
        "multicast-unavailable",
        "multicast-partial",
        "udp-read-failed",
    ):
        assert f"`{reason}`" in source
    for value in ("partial=true", "partial=false", "LAN discovery listener restored"):
        assert f"`{value}`" in source
    diagnostics = (GUIDES / f"diagnostics{suffix}.md").read_text(encoding="utf-8")
    assert f"(mesh-lan{suffix}.md)" in diagnostics
    for target in re.findall(r"\]\(([^)]+)\)", source):
        assert (GUIDES / target).is_file()


def test_both_group_guides_use_the_same_files_roles_and_deadlines():
    parser = _build_parser()
    examples = []
    for suffix in ("", ".ru"):
        guide = (GUIDES / f"mesh-groups{suffix}.md").read_text(encoding="utf-8")
        assert "sequenceDiagram" in guide and "ACP-GROUP-V1:" in guide
        for target in re.findall(r"\]\(([^)]+)\)", guide):
            assert (GUIDES / target).is_file()
        lines = re.findall(r"^acpgw (.+)$", guide, re.M)
        commands = [parser.parse_args(shlex.split(line)) for line in lines]
        assert all(c.command == "mesh" and c.mesh_action == "group" for c in commands)
        examples.append([vars(c) | {"lang": None} for c in commands])
    assert examples[0] == examples[1]
    actions = [c.group_action for c in commands]
    assert actions == [
        "identity",
        "identity",
        "invite",
        "inspect",
        "inspect",
        "accept",
        "accept",
        "decline",
        "finish",
        "apply",
        "status",
        "check",
        "check",
        "check",
        "export",
        "export",
        "leave",
        "retire",
        "apply",
    ]
    first, second, proposal, plain, qr, a, b, no, final, apply, status = commands[:11]
    assert proposal.member == [[first.out.as_posix(), a.roles], [second.out.as_posix(), b.roles]]
    assert proposal.out == plain.offer == qr.offer == a.offer == b.offer == no.offer
    assert qr.qr and not qr.json and not plain.qr
    assert a.compare == b.compare == no.compare == "CODE"
    assert a.ttl == proposal.ttl == 3600 and b.ttl == 1800
    assert final.vote == [a.out, b.out] and no.out not in final.vote
    assert final.out == apply.document
    assert all(c.name == status.name for c in commands if hasattr(c, "name"))
    request, view, incoming, member, issuer, _, retire, stop = commands[11:]
    assert (request.operation, view.operation) == ("request", "view")
    assert request.peer == view.peer and incoming.peer != view.peer and incoming.incoming
    assert not member.issuer and issuer.issuer
    assert retire.out == stop.document
    outputs = [c.out for c in commands if hasattr(c, "out")]
    assert len(set(outputs)) == len(outputs) and all(f.parent == Path("exchange") for f in outputs)


def test_discovery_consent_guides_agree_on_direction_and_artifacts():
    parser = _build_parser()
    examples = []
    for suffix in ("", ".ru"):
        guide = (GUIDES / f"mesh-links{suffix}.md").read_text(encoding="utf-8")
        assert "sequenceDiagram" in guide and "128" in guide
        for target in re.findall(r"\]\(([^)]+)\)", guide):
            assert (GUIDES / target).is_file()
        lines = re.findall(r"^acpgw (.+)$", guide, re.M)
        commands = [parser.parse_args(shlex.split(line)) for line in lines]
        assert all(
            c.command == "mesh" and c.mesh_action == "link" and c.name == "home" for c in commands
        )
        examples.append([vars(c) | {"lang": None} for c in commands])
    assert examples[0] == examples[1]
    assert [c.link_action for c in commands] == [
        "agree",
        "agree",
        "seal",
        "forward",
        "receive",
        "confirm",
        "apply",
        "status",
        "status",
        "export",
        "export",
        "revoke",
    ]
    first, second, box, send, read, confirm, apply, left, right, copy, back, stop = commands
    assert (first.role, second.role) == ("client", "relay")
    assert (
        first.peer == left.peer == stop.peer == back.to
        and second.peer == right.peer == copy.peer == back.peer
    )
    assert not copy.to and first.peer != second.peer
    sequence = [second, box, send, read, confirm, apply]
    for before, after in pairwise(sequence):
        assert before.out == after.document
    files = [c.out for c in commands if hasattr(c, "out")]
    assert len(set(files)) == len(files) and all(f.parent == Path("exchange") for f in files)


def test_group_lan_examples_select_the_approved_direction_and_do_not_mix_manual_keys():
    parser = _build_parser()
    examples = []
    for suffix in ("", ".ru"):
        guide = (GUIDES / f"mesh-group-lan{suffix}.md").read_text(encoding="utf-8")
        assert "flowchart LR" in guide and "HTTP 401" in guide
        for target in re.findall(r"\]\(([^)]+)\)", guide):
            assert (GUIDES / target).is_file()
        desktop, mini = topology(guide, first_pair=False)
        lines = re.findall(r"^acpgw (.+)$", guide, re.M)
        commands = [parser.parse_args(shlex.split(line)) for line in lines]
        examples.append((desktop, mini, lines))
    assert examples[0] == examples[1]
    assert desktop.paths == mini.paths == (("pc_desk", "pc_mini"),)
    assert desktop.group_pairs("pc_desk") == {"pc_mini": ("home", False)}
    assert mini.group_pairs("pc_mini") == {"pc_desk": ("home", True)}
    assert desktop.peers["pc_mini"].port == mini.listen.port == 8768
    assert desktop.lan_interfaces[0].network == mini.lan_interfaces[0].network
    assert not desktop.leaf_id and not mini.leaf_id
    assert [c.mesh_action for c in commands] == ["group"] * 9 + [
        "interfaces",
        "check",
        "check",
        "link",
    ]
    desk, relay, invite, view, vote, consent, finish, apply, status, _, check, probe, stop = (
        commands
    )
    assert [c.group_action for c in commands[:9]] == [
        "identity",
        "identity",
        "invite",
        "inspect",
        "accept",
        "accept",
        "finish",
        "apply",
        "status",
    ]
    assert invite.name == finish.name == status.name == stop.name == "home"
    assert invite.member == [[desk.out.as_posix(), "worker"], [relay.out.as_posix(), "relay"]]
    assert invite.out == view.offer == vote.offer == consent.offer
    assert vote.compare == consent.compare == "CODE"
    assert (vote.roles, consent.roles) == ("worker", "relay")
    assert vote.ttl == invite.ttl and consent.ttl == 1800
    assert finish.vote == [vote.out, consent.out] and finish.out == apply.document
    outputs = [c.out for c in commands if hasattr(c, "out")]
    assert len(set(outputs)) == len(outputs) and all(f.parent == Path("exchange") for f in outputs)
    assert invite.ttl == 3600 and not check.dispatcher_url and check.probe is None
    assert probe.probe == 1 and not probe.dispatcher_url
    assert stop.link_action == "revoke" and stop.peer == "pc_mini"


def test_adaptive_example_uses_three_members_and_two_fixed_route_numbers():
    parser = _build_parser()
    examples = []
    for suffix in ("", ".ru"):
        guide = (GUIDES / f"mesh-adaptive{suffix}.md").read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)]+)\)", guide):
            assert (GUIDES / target).is_file()
        assert "flowchart LR" in guide and "0 → 2" in guide
        desktop, mini, spare = topology(guide, first_pair=False)
        lines = re.findall(r"^acpgw (.+)$", guide, re.M)
        commands = [parser.parse_args(shlex.split(line)) for line in lines]
        examples.append((desktop, mini, spare, lines))
    assert examples[0] == examples[1]
    assert desktop.route_selection == "adaptive"
    assert not desktop.probe_interval_seconds and not desktop.report_health
    assert desktop.fallback_costs == {"pc_mini": 0, "pc_spare": 0}
    assert [c.mesh_action for c in commands] == ["group", "interfaces", "check", "check", "check"]
    invite, _, check, *probes = commands
    assert invite.group_action == "invite" and invite.name == "home"
    assert invite.member == [
        ["exchange/desk.reg", "worker"],
        ["exchange/mini.reg", "relay"],
        ["exchange/spare.reg", "relay"],
    ]
    assert check.dispatcher_url is None and check.probe is None
    assert [c.probe for c in probes] == [1, 2]
    for peer, relay, probe in zip(("pc_mini", "pc_spare"), (mini, spare), probes, strict=True):
        assert desktop.routes("pc_desk")[probe.probe - 1] == ("pc_desk", peer)
        assert relay.paths == (("pc_desk", peer),)
        assert relay.group_pairs(peer) == {"pc_desk": ("home", True)}
        assert desktop.group_pairs("pc_desk")[peer] == ("home", False)
        assert desktop.peers[peer].port == relay.listen.port
        assert desktop.lan_interfaces[0].network == relay.lan_interfaces[0].network
        assert not relay.routes(peer)
