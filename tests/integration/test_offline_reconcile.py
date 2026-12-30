"""An owner's decision, a split network and two independent connection lifetimes."""

import json
import threading
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import (
    offline,
    offline_agent,
    offline_clock,
    offline_grant,
    offline_target,
    protocol,
)
from acp_gateway.connectors import (
    offline_publication as pub,
)
from acp_gateway.connectors.offline_evidence import explain_check
from acp_gateway.connectors.offline_grant import Grant
from acp_gateway.storage import Store
from fakes.offline import SAMPLE
from fakes.offline_agent import ALIAS, setup

PIN = "AB:" * 31 + "AB"


@pytest.fixture
def island(tmp_path, monkeypatch):
    cfg = setup(tmp_path)
    settings = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    settings["connector"].update(publish_offline_results=True, publish_offline_agent_results=True)
    cfg.config_path.write_text(json.dumps(settings), encoding="utf-8")
    cfg = load_config(cfg.config_path, cfg.env_file)
    s = SimpleNamespace(utc=1_798_000_000, mono=100, cfg=cfg, calls=[])
    # Keep all clocks on the same virtual timeline, including on slow disks.
    monkeypatch.setattr(offline, "now", lambda: s.utc)
    monkeypatch.setattr(offline_grant, "monotonic", lambda: s.mono)
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: s.mono * offline_clock.NS)
    offline.execute(cfg, "enable")
    s.identity = offline._owner(cfg)
    computer, owner = s.identity
    s.contact = SimpleNamespace(
        peer="mini",
        computer=computer,
        owner=owner,
        pin=PIN,
        server=True,
        pair=SimpleNamespace(current=lambda: True),
    )

    def read_report(path):
        s.calls.append("test-report")
        return SAMPLE

    def observe(target):
        s.calls.append("agent-check")
        return "unavailable"

    monkeypatch.setattr(offline, "read_report", read_report)
    monkeypatch.setattr(offline_target, "check", observe)
    return s


def _contact(s, agent, decision):
    task = (
        offline_agent.execute(s.cfg, "prepare", alias=ALIAS)
        if agent
        else offline.execute(s.cfg, "prepare")
    )
    key = task["task_id"]
    prefix = "agent-" if agent else ""
    grant = Grant.issue(s.cfg, s.contact, key, fingerprint=PIN, agent=agent, confirm_run=True)

    def invoke(lease, action, *, peer="mini", task_id=key):
        return lease.perform(peer, prefix + action, task_id, until=s.mono + 10)

    for action, opts in (
        ("request", {"peer": "other"}),
        ("request", {"task_id": uuid4().hex}),
        ("run", {}),
        ("approve", {}),
        ("shell", {}),
        ("publish", {}),
    ):
        with pytest.raises(ValueError):
            invoke(grant, action, **opts)
    assert not s.calls and grant.pending is None
    if decision == "cancel-first":
        api = offline_agent if agent else offline
        api.execute(s.cfg, "cancel", task_id=key)
        with pytest.raises(ValueError):
            invoke(grant, "request")
    else:
        assert invoke(grant, "request")["confirmation"] == "requested"
        question = grant.pending
        assert question.computer == "home" and not s.calls
        if decision == "cancel-pending":
            api = offline_agent if agent else offline
            api.execute(s.cfg, "cancel", task_id=key)
        grant.decide(question, approve=True)
        with pytest.raises(ValueError):
            grant.decide(question, approve=True)
    fresh = Grant.issue(s.cfg, s.contact, key, fingerprint=PIN, agent=agent)
    with pytest.raises(ValueError):
        invoke(grant, "show")
    saved = invoke(fresh, "show")
    assert saved == invoke(fresh, "show")
    with pytest.raises(ValueError):
        invoke(fresh, "run")
    fresh.close()
    if agent:
        status = explain_check(saved)
        assert status["model_access"] == "disabled"
        assert status["model_availability"] == "unverified"
        assert "agent" not in saved
    return saved


@pytest.mark.parametrize("agent", [False, True], ids=["report", "agent"])
@pytest.mark.parametrize("decision", ["approve", "cancel-first", "cancel-pending"])
def test_split_until_after_local_decision_and_lost_receipt(island, tmp_path, agent, decision):
    s = island
    saved = _contact(s, agent, decision)
    key = saved["task_id"]
    approved = decision == "approve"
    assert saved["state"] == (("failed" if agent else "succeeded") if approved else "cancelled")
    assert s.calls == ([saved["action"]] if approved else [])
    args = {"agent": agent}
    assert pub.delivery(s.cfg, "publish", key, **args)["delivery"] == "queued"

    def claim(epoch):
        cfg = load_config(s.cfg.config_path, s.cfg.env_file)
        frame = pub.claim(cfg, s.identity, epoch, threading.Event(), **args)
        return protocol.decode_frame(protocol.encode_frame(frame))

    def receipt(frame):
        schema = protocol.OfflineAgentAck if agent else protocol.OfflineAck
        return schema(epoch=frame.epoch, request=frame.request, task_id=key, status="stored")

    # The dispatcher was absent during the local decision. Lose the first
    # acknowledgement after committing, then restart both sides.
    data = tmp_path / "dispatcher"
    first = claim(uuid4())
    with closing(Store.open_in(data)) as store:
        store.computers.issue("home", tmp_path / "home.key", display_name="Home")
        store.computers.connection_opened("home", first.epoch, ["work"])
        assert store.offline_reports.receive("home", 1, first, now=s.utc) == "stored"
        store.computers.connection_closed("home", first.epoch, "lost_contact")
    assert pub.delivery(s.cfg, "delivery", key, **args)["delivery"] == "unconfirmed"
    received = s.utc
    s.utc += pub.RETRY_SECONDS
    s.mono += pub.RETRY_SECONDS
    second = claim(uuid4())
    assert first.report == second.report and first.request != second.request
    with closing(Store.open_in(data)) as store:
        store.computers.connection_opened("home", second.epoch, ["work"])
        with pytest.raises(protocol.ProtocolError):
            store.offline_reports.receive("home", 1, first, now=s.utc)
        assert store.offline_reports.receive("home", 1, second, now=s.utc) == "stored"
        assert not pub.acknowledge(s.cfg, s.identity, receipt(first))
        assert pub.acknowledge(s.cfg, s.identity, receipt(second))
        expected = saved | {"received_at": received}
        assert store.offline_reports.recent("home", now=s.utc, **args) == [expected]
        assert not store.offline_reports.recent("home", now=s.utc, agent=not agent)
    assert pub.delivery(s.cfg, "delivery", key, **args)["delivery"] == "delivered"
    assert pub.claim(s.cfg, s.identity, uuid4(), threading.Event(), **args) is None
    assert s.calls == ([saved["action"]] if approved else [])


@pytest.mark.parametrize("agent", [False, True])
def test_clock_skew_during_local_confirmation_requires_a_new_grant(island, agent):
    s = island
    task = (
        offline_agent.execute(s.cfg, "prepare", alias=ALIAS)
        if agent
        else offline.execute(s.cfg, "prepare")
    )
    key = task["task_id"]
    grant = Grant.issue(s.cfg, s.contact, key, fingerprint=PIN, agent=agent, confirm_run=True)
    prefix = "agent-" if agent else ""
    grant.perform("mini", prefix + "request", key, until=s.mono + 10)
    pending = grant.pending
    s.mono += 3
    with pytest.raises(ValueError):
        grant.decide(pending, approve=True)
    # Catching up UTC cannot reopen an observed time anomaly.
    s.utc += 3
    with pytest.raises(ValueError):
        grant.perform("mini", prefix + "show", key, until=s.mono + 10)
    assert not s.calls
    assert pub.delivery(s.cfg, "delivery", key, agent=agent)["delivery"] == "not_published"
    fresh = Grant.issue(s.cfg, s.contact, key, fingerprint=PIN, agent=agent)
    current = fresh.perform("mini", prefix + "show", key, until=s.mono + 10)
    assert current["state"] == "prepared"
    assert not s.calls
