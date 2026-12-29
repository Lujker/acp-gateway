"""Explain one saved outcome without claiming a live model or making another call."""

import json
import re
from argparse import ArgumentParser

import pytest

from acp_gateway.cli import offline as cli
from acp_gateway.connectors import (
    offline,
    offline_agent,
    offline_contact,
    offline_share,
    offline_target,
)
from fakes.offline_agent import ALIAS, setup

JOB = "ae" * 16


def options(*args):
    parser = ArgumentParser()
    cli.add_commands(parser.add_subparsers())
    return parser.parse_args(["offline", "agent", *args])


def remote(verb):
    return options(
        "remote", "mini", verb, JOB, "--link", "lo", "192.168.10.0/24", "--explain", "--json"
    )


@pytest.mark.parametrize(
    "state,endpoint,admission,step",
    [
        ("prepared", None, "pending", "check-permission"),
        ("cancelled", None, "not-started", "prepare-new-id"),
        ("expired", None, "not-started", "prepare-new-id"),
        ("unknown", None, "reserved", "read-same-id"),
        ("succeeded", "reachable", "completed", "recorded-only"),
        ("failed", "auth-required", "completed", "check-credentials"),
        ("failed", "incompatible", "completed", "check-protocol"),
        ("failed", "unavailable", "completed", "check-local-agent"),
    ],
)
def test_one_authorized_read_only(monkeypatch, capsys, state, endpoint, admission, step):
    calls = []
    monkeypatch.setattr(offline_contact.Contact, "open", lambda *a, **k: object())
    monkeypatch.setattr(offline_contact, "interfaces", lambda x: ())

    async def exchange(contact, links, port, command, task):
        calls.append((command, task))
        saved = dict(
            computer="mini",
            task_id=JOB,
            action="agent-check",
            state=state,
            created_at=100,
            expires_at=300,
            updated_at=120,
            agent="private-profile",
        )
        if endpoint:
            saved["result"] = {"endpoint": endpoint, "model": "unverified"}
        return saved

    monkeypatch.setattr(offline_share, "exchange", exchange)
    assert cli.run(None, remote("show")) == 0
    assert calls == [("agent-show", JOB)]
    value = json.loads(capsys.readouterr().out)
    assert value == dict(
        computer="mini",
        task_id=JOB,
        action="agent-check",
        state=state,
        updated_at=120,
        admission=admission,
        endpoint=endpoint,
        model_access="disabled",
        model_availability="unverified",
        next_step=step,
    )


@pytest.mark.parametrize("verb", ["request", "run", "cancel"])
def test_explanation_refuses_writes_before_opening_a_contact(monkeypatch, verb):
    monkeypatch.setattr(offline_contact.Contact, "open", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(ValueError, match="show"):
        cli.run(None, remote(verb))


def test_local_show_explains_frozen_result_without_repeating_it(tmp_path, capsys, monkeypatch):
    cfg = setup(tmp_path)
    offline.execute(cfg, "enable")
    key = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    calls = []
    monkeypatch.setattr(offline_target, "check", lambda target: calls.append(1) or "reachable")
    recorded = offline_agent.execute(cfg, "run", task_id=key)
    assert cli.run(cfg, options("show", key, "--explain")) == 0
    text = capsys.readouterr().out
    assert "reachable" in text and "unverified" in text and "disabled" in text
    assert "source clock" in text and not re.search(rf"\b{re.escape(ALIAS)}\b", text)
    assert cli.run(cfg, options("show", key, "--explain", "--json")) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["model_access"] == "disabled" and view["updated_at"] == recorded["updated_at"]
    assert view["next_step"] == "recorded-only" and "agent" not in view
    assert cli.run(cfg, options("show", key, "--json")) == 0
    assert json.loads(capsys.readouterr().out) == recorded
    assert calls == [1]
