"""The local API handoff and both quick starts are executable offline."""

import json
import re
import shlex
import socket
from pathlib import Path

import pytest
import yaml

import client_schema
from acp_gateway.cli.addresses import address_plan
from acp_gateway.cli.main import _build_parser
from acp_gateway.config import Settings

ROOT = Path(__file__).resolve().parents[2]


def test_exported_openapi_matches_the_local_read_only_contract(monkeypatch):
    def no_connection(*args, **kwargs):
        pytest.fail("the schema must be available offline")

    monkeypatch.setattr(socket, "create_connection", no_connection)
    spec = client_schema.contract()
    assert spec == json.loads(client_schema.SCHEMA.read_text(encoding="utf-8"))
    assert set(spec["paths"]) == {
        "/api/v1/" + route
        for route in (
            "me",
            "nodes",
            "events",
            "tasks",
            "tasks/{job_id}",
            "tasks/{job_id}/result",
            "tasks/{job_id}/timeline",
        )
    }
    assert set(spec["components"]["securitySchemes"]) == {"DeviceBearer"}
    assert "token" not in spec["components"]["schemas"]["DeviceInfo"]["properties"]
    assert spec["paths"]["/api/v1/events"]["get"]["responses"]["200"]["content"].get(
        "text/event-stream"
    )


@pytest.mark.parametrize("filename", ["client-hub.md", "client-hub.ru.md"])
def test_quick_starts_use_valid_flags_addresses_and_relative_links(filename):
    path = ROOT / "docs" / "setup" / filename
    guide = path.read_text(encoding="utf-8")
    (example,) = re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", guide, re.S)
    plan = address_plan(Settings.model_validate(yaml.safe_load(example)))
    assert plan["public_url"] == "wss://gateway.example.org/acpgw/connect"
    assert plan["public_url"] in guide and plan["pairing_url"] in guide
    assert plan["listen"] == "ws://127.0.0.1:8766/acpgw/connect"
    assert plan["aliases"] == {"desk.example.org": "home", "lab.example.org": "work"}
    parser = _build_parser()
    commands = set()
    for block in re.findall(r"\x60{3}console\n(.*?)\x60{3}", guide, re.S):
        for command in block.splitlines():
            assert command.startswith("acpgw ")
            commands.add(parser.parse_args(shlex.split(command)[1:]).command)
    assert commands >= {"devices", "inbox", "addresses", "config", "sessions"}
    for href in re.findall(r"\]\(([^)]+)\)", guide):
        file, _, anchor = href.partition("#")
        target = path.parent / file if file else path
        assert target.is_file(), href
        if anchor:
            headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
            assert anchor in ["-".join(title.lower().split()) for title in headings]


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_opt_in_result_recovery_instructions_use_the_real_settings(suffix):
    guide = (ROOT / "docs" / "setup" / f"result-recovery{suffix}.md").read_text(encoding="utf-8")
    (example,) = re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", guide, re.S)
    assert Settings.model_validate(yaml.safe_load(example)).connector.result_recovery
    assert not Settings().connector.result_recovery
    for word in ("4096", "8192", "24", "WSS", "recovered_at", "result_recovered", "interrupted"):
        assert word in guide


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_standby_guide_has_parseable_settings_commands_and_schema(suffix):
    from acp_gateway.storage.db import _migrations

    file = ROOT / "docs" / "setup" / f"standby{suffix}.md"
    guide = file.read_text(encoding="utf-8")
    (example,) = re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", guide, re.S)
    assert Settings.model_validate(yaml.safe_load(example)).gateway.local_standby
    assert not Settings().gateway.local_standby
    version = str(_migrations()[-1][0])
    for name in ("standby", "result-recovery", "client-hub"):
        text = (file.parent / f"{name}{suffix}.md").read_text(encoding="utf-8")
        assert ("схемы " if suffix else "schema ") + version in text or "схему " + version in text
    parser = _build_parser()
    commands = [
        parser.parse_args(shlex.split(line)) for line in re.findall(r"^acpgw (.+)$", guide, re.M)
    ]
    assert [cmd.standby for cmd in commands if cmd.command == "serve"] == [False, True]
    assert [cmd.timeline for cmd in commands if cmd.command == "inbox"] == [False, True]
    for line in re.findall(r"\x60acpgw (maintenance [^\x60]+)\x60", guide):
        assert parser.parse_args(shlex.split(line)).command == "maintenance"
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (file.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_offline_guide_matches_cli_and_default_policy(suffix):
    guide_path = ROOT / "docs" / "setup" / f"offline{suffix}.md"
    guide = guide_path.read_text(encoding="utf-8")
    (example,) = re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", guide, re.S)
    assert Settings.model_validate(yaml.safe_load(example)).connector.offline_worker
    assert not Settings().connector.offline_worker
    parser = _build_parser()
    commands = [
        parser.parse_args(shlex.split(line)) for line in re.findall(r"^acpgw (.+)$", guide, re.M)
    ]
    assert {c.offline_action for c in commands if c.command == "offline"} == {
        "status",
        "enable",
        "prepare",
        "run",
        "queue",
        "show",
        "list",
        "cancel",
        "results",
        "disable",
    }
    for term in (
        "test-report.json",
        "512",
        "1024",
        "900",
        "unknown",
        "relay_only",
        "tasks.lock",
        "remaining_seconds",
        "v2",
        "stopped_unconfirmed",
        "CLOCK_BOOTTIME",
        "QueryPerformanceCounter",
        "10:01:58",
        "10:02:00",
    ):
        assert term in guide
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (guide_path.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_scoped_report_share_guides_use_explicit_links_and_safe_defaults(suffix):
    from acp_gateway.connectors.offline_contact import interfaces, validate_port

    guide_path = ROOT / "docs" / "setup" / f"offline-share{suffix}.md"
    guide = guide_path.read_text(encoding="utf-8")
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    en = (guide_path.parent / "offline-share.md").read_text(encoding="utf-8")
    assert commands == re.findall(r"^acpgw (.+)$", en, re.M)
    parser = _build_parser()
    args = [parser.parse_args(shlex.split(line)) for line in commands]
    grants = [c for c in args if getattr(c, "offline_action", None) == "share"]
    calls = [c for c in args if getattr(c, "offline_action", None) == "remote"]
    assert [c.operation for c in calls] == ["show", "run", "cancel"]
    first, second = grants
    assert (first.allow_run, first.allow_cancel, first.ttl) == (False, False, 180)
    assert (second.allow_run, second.allow_cancel, second.ttl) == (True, True, 300)
    for cmd in grants + calls:
        validate_port(cmd.port)
        assert cmd.task_id == "TASK_ID" and cmd.port == 8769
        assert str(interfaces(cmd.link)[0].network) == "192.168.10.0/24"
        if cmd.offline_action == "share":
            assert cmd.peer == "home" and cmd.fingerprint == "HOME_PIN"
        else:
            assert cmd.peer == "mini" and cmd.json
    for term in ("unknown", "relay_only", "leaf_id", "239.255.87.68", "Ctrl+C", "600"):
        assert term in guide
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (guide_path.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_offline_delivery_examples_match_the_wire_and_both_cli_roles(suffix):
    from acp_gateway.connectors.protocol import OfflineSummary
    from acp_gateway.storage.db import _migrations

    file = ROOT / "docs" / "setup" / f"offline-delivery{suffix}.md"
    guide = file.read_text(encoding="utf-8")
    dispatcher, pc = [
        Settings.model_validate(yaml.safe_load(example)).connector
        for example in re.findall(r"`{3}yaml\n(.*?)`{3}", guide, re.S)
    ]
    assert dispatcher.enabled and dispatcher.tls_cert and dispatcher.tls_key
    assert dispatcher.accept_offline_results and not dispatcher.publish_offline_results
    assert pc.publish_offline_results and not pc.accept_offline_results
    version = _migrations()[-1][0]
    assert ("схемы " if suffix else "schema ") + str(version) in guide
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    en = (file.parent / "offline-delivery.md").read_text(encoding="utf-8")
    assert commands == re.findall(r"^acpgw (.+)$", en, re.M)
    parser = _build_parser()
    args = [parser.parse_args(shlex.split(line)) for line in commands]
    assert [a.offline_action for a in args if a.command == "offline"] == [
        "results",
        "publish",
        "delivery",
        "stop-delivery",
    ]
    assert args[1].ttl == 900 and args[1].task_id == "TASK_ID"
    selected, all_reports = [a for a in args if a.command == "computers"]
    assert selected.computer_command == all_reports.computer_command == "reports"
    assert selected.computer_id == all_reports.computer_id == "home"
    assert selected.task_id == "TASK_ID" and all_reports.task_id is None
    (sample,) = re.findall(r"`{3}json\n(.*?)`{3}", guide, re.S)
    (entry,) = json.loads(sample)
    assert entry.pop("computer") == "home" and entry.pop("received_at") >= entry["updated_at"]
    assert OfflineSummary.model_validate(entry).result.failed == 1
    for term in ("expired_unconfirmed", "stopped_unconfirmed", "conflict", "512", "8192", "WSS"):
        assert term in guide
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (file.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_offline_agent_delivery_examples_and_separate_permissions(suffix):
    from acp_gateway.connectors.protocol import OfflineAgentSummary
    from acp_gateway.storage.db import _migrations

    file = ROOT / "docs" / "setup" / f"offline-agent-delivery{suffix}.md"
    guide = file.read_text(encoding="utf-8")
    dispatcher, pc = [
        Settings.model_validate(yaml.safe_load(example)).connector
        for example in re.findall(r"`{3}yaml\n(.*?)`{3}", guide, re.S)
    ]
    assert dispatcher.enabled and dispatcher.tls_cert and dispatcher.tls_key
    assert dispatcher.accept_offline_agent_results and not dispatcher.publish_offline_agent_results
    assert pc.publish_offline_agent_results and not pc.accept_offline_agent_results
    assert pc.offline_agent_checks == ("lab",)
    for policy in [dispatcher, pc]:
        assert not policy.accept_offline_results and not policy.publish_offline_results
    assert ("схемы " if suffix else "schema ") + str(_migrations()[-1][0]) in guide
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    en = (file.parent / "offline-agent-delivery.md").read_text(encoding="utf-8")
    assert commands == re.findall(r"^acpgw (.+)$", en, re.M)
    parser = _build_parser()
    args = [parser.parse_args(shlex.split(line)) for line in commands]
    local = [a for a in args if a.command == "offline"]
    assert all(a.offline_action == "agent" and a.task_id == "CHECK_ID" for a in local)
    assert [a.agent_action for a in local] == ["show", "publish", "delivery", "stop-delivery"]
    assert local[0].explain and local[0].json and local[1].ttl == 900 and local[2].json
    selected, all_checks = [a for a in args if a.command == "computers"]
    assert selected.computer_command == all_checks.computer_command == "agent-checks"
    assert selected.computer_id == all_checks.computer_id == "home"
    assert selected.task_id == "CHECK_ID" and all_checks.task_id is None
    (sample,) = re.findall(r"`{3}json\n(.*?)`{3}", guide, re.S)
    (entry,) = json.loads(sample)
    assert entry.pop("computer") == "home" and entry.pop("received_at") >= entry["updated_at"]
    saved = OfflineAgentSummary.model_validate(entry)
    assert saved.result.endpoint == "unavailable" and saved.result.model == "unverified"
    for term in (
        "unknown",
        "stopped_unconfirmed",
        "expired_unconfirmed",
        "conflict",
        "512",
        "8192",
    ):
        assert term in guide
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (file.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_offline_agent_guides_bind_one_profile_and_one_operation(suffix, tmp_path):
    from acp_gateway.connectors import offline_wire
    from acp_gateway.connectors.offline_contact import interfaces

    file = ROOT / "docs" / "setup" / f"offline-agent{suffix}.md"
    guide = file.read_text(encoding="utf-8")
    en = (file.parent / "offline-agent.md").read_text(encoding="utf-8")
    examples = re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", guide, re.S)
    assert examples == re.findall(r"\x60{3}yaml\n(.*?)\x60{3}", en, re.S)
    connector, goose, hermes = [yaml.safe_load(text) for text in examples]
    pin = goose["agents"][0].pop("tls_fingerprint")
    assert pin == "GOOSE_CERT_SHA256"
    goose["agents"][0]["tls_fingerprint"] = "4B" * 32
    settings = hermes["agents"][0]["hermes"]
    assert settings["lock_dir"].startswith("/home/")
    settings["lock_dir"] = str(tmp_path)
    for record in (goose, hermes):
        cfg = Settings.model_validate(connector | record)
        assert cfg.connector.offline_agent_checks == (cfg.agents[0].alias,) == ("lab",)
        assert cfg.agents[0].kind in ("goose", "hermes")
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    assert commands == re.findall(r"^acpgw (.+)$", en, re.M)
    parser = _build_parser()
    args = [parser.parse_args(shlex.split(line)) for line in commands]
    agent = [x for x in args if getattr(x, "offline_action", None) == "agent"]
    assert [a.agent_action for a in agent] == [
        "prepare",
        "run",
        "show",
        "list",
        "show",
        "show",
        "share",
        "remote",
        "remote",
        "prepare",
        "share",
        "remote",
        "remote",
        "cancel",
    ]
    assert [(a.alias, a.ttl) for a in agent if a.agent_action == "prepare"] == [
        ("lab", 300),
        ("lab", 120),
    ]
    assert [(a.allow_run, a.allow_cancel) for a in agent if a.agent_action == "share"] == [
        (False, False),
        (True, True),
    ]
    for cmd in agent:
        if cmd.agent_action in {"share", "remote"}:
            assert cmd.task_id == "CHECK_ID" and cmd.port == 8769
            assert str(interfaces(cmd.link)[0].network) == "192.168.10.0/24"
        if cmd.agent_action == "share":
            assert cmd.fingerprint == "HOME_PIN" and cmd.peer == "home"
    remote = [a for a in agent if a.agent_action == "remote"]
    assert [a.operation for a in remote] == ["show", "show", "run", "cancel"]
    views = [a for a in agent if getattr(a, "explain", False)]
    assert [(a.agent_action, a.json) for a in views] == [
        ("show", False),
        ("show", True),
        ("remote", True),
    ]
    assert all(term in guide for term in ("model_access=disabled", "model_availability=unverified"))
    (sample,) = re.findall(r"\x60{3}json\n(.*?)\x60{3}", guide, re.S)
    task = json.loads(sample)
    assert task["result"]["model"] == "unverified"
    request = offline_wire.request(b"T" * 16, "agent-run", task["task_id"])
    reply = offline_wire.response(request, task)
    assert offline_wire.unpack(request, reply, remote[2].peer) == task
    for term in (
        "unknown",
        "auth-required",
        "reachable",
        "unavailable",
        "incompatible",
        "128",
        "900",
    ):
        assert term in guide
    for target in re.findall(r"\]\(([^)]+)\)", guide):
        assert (file.parent / target).is_file()


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_offline_access_table_documents_settings_that_default_to_off(suffix):
    guide = (ROOT / "docs" / "setup" / f"offline{suffix}.md").read_text(encoding="utf-8")
    fields = {
        "offline_worker": False,
        "offline_agent_checks": (),
        "publish_offline_results": False,
        "accept_offline_results": False,
        "publish_offline_agent_results": False,
        "accept_offline_agent_results": False,
        "mesh": None,
    }
    settings = Settings().connector
    for name, value in fields.items():
        assert getattr(settings, name) == value
        if name != "mesh":
            assert any(line.startswith("|") and f"`{name}`" in line for line in guide.splitlines())
    assert f"(mesh-lan{suffix}.md)" in guide
    assert "`offline disable`" in guide


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_one_time_local_decision_examples_match_the_roles(suffix):
    from acp_gateway.connectors.offline_grant import CONFIRM_SECONDS

    folder = ROOT / "docs" / "setup"
    path = folder / f"offline-confirm{suffix}.md"
    guide = path.read_text(encoding="utf-8")
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    assert commands == re.findall(
        r"^acpgw (.+)$", (folder / "offline-confirm.md").read_text(encoding="utf-8"), re.M
    )
    parser = _build_parser()
    args = [parser.parse_args(shlex.split(line)) for line in commands]
    assert len(args) == 6
    for i, task_id in enumerate(("TASK_ID", "CHECK_ID")):
        share, request, show = args[3 * i : 3 * i + 3]
        assert share.confirm_run and not share.allow_run and not share.allow_cancel
        assert share.peer == "home" and share.fingerprint == "HOME_PIN"
        assert request.operation == "request" and show.operation == "show"
        assert request.peer == show.peer == "mini"
        assert request.json and show.json
        for cmd in (share, request, show):
            assert cmd.task_id == task_id and cmd.port == 8769
            assert (cmd.offline_action == "agent") == bool(i)
    for term in (str(CONFIRM_SECONDS), "unknown", "requested", "prepared", "unverified", "Ctrl+C"):
        assert term in guide
    for ref in re.findall(r"\]\(([^)]+)\)", guide):
        assert (folder / ref).is_file()
    for name in ("share", "agent"):
        assert f"({path.name})" in (folder / f"offline-{name}{suffix}.md").read_text(
            encoding="utf-8"
        )


@pytest.mark.parametrize(("suffix", "lang"), [("", "en"), (".ru", "ru")])
def test_diagnostic_commands_and_examples_match_both_live_renderers(
    suffix, lang, capsys, monkeypatch
):
    from acp_gateway import diagnostics
    from acp_gateway.cli.inbox_view import InboxView
    from unit.test_diagnostics import NOW, at, route, sample

    monkeypatch.setenv("NO_COLOR", "1")
    path = ROOT / "docs" / "setup" / f"diagnostics{suffix}.md"
    guide = path.read_text(encoding="utf-8")
    commands = re.findall(r"^acpgw (.+)$", guide, re.M)
    parser = _build_parser()
    examples = [parser.parse_args(shlex.split(line)) for line in commands]
    assert [cmd.command for cmd in examples] == ["inbox"] * 3 + ["offline"] * 2 + ["computers"] * 2
    assert all(cmd.explain and cmd.lang == lang for cmd in examples)
    assert (
        examples[0].nodes and examples[1].channel == "telegram" and examples[2].job_id == "JOB_ID"
    )
    assert [getattr(cmd, "agent_action", cmd.offline_action) for cmd in examples[3:5]] == [
        "delivery"
    ] * 2
    assert [cmd.task_id for cmd in examples[3:5]] == [cmd.task_id for cmd in examples[5:]]
    checks = route([sample("timeout"), sample("auth-required", via=["mini"])])
    task = diagnostics.task(
        {
            "id": "job_1",
            "status": "completed",
            "delivery": "failed",
            "channel": "telegram",
            "finished_at": at(12),
        },
        NOW,
    )
    InboxView(lang, False).explain([checks, task])
    (screen,) = re.findall(r"`{3}text\n(.*?)`{3}", guide, re.S)
    assert capsys.readouterr().out == screen
