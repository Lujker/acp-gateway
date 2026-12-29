"""One local decision after a signed-in peer requests a prepared task."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import (
    offline,
    offline_agent,
    offline_clock,
    offline_grant,
    offline_target,
)
from fakes.offline import SAMPLE
from fakes.offline_agent import ALIAS, settings, setup

PIN = "AB:" * 31 + "AB"


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = setup(tmp_path)
    clock = SimpleNamespace(utc=1_798_000_000, mono=100, tick=100)
    monkeypatch.setattr(offline, "now", lambda: clock.utc)
    monkeypatch.setattr(offline_grant, "monotonic", lambda: clock.mono)
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: clock.tick * offline_clock.NS)
    offline.execute(cfg, "enable")
    computer, owner = offline._owner(cfg)
    online = [True]
    contact = SimpleNamespace(
        peer="mini",
        computer=computer,
        owner=owner,
        pin=PIN,
        server=True,
        pair=SimpleNamespace(current=lambda: online[0]),
    )
    report = offline.execute(cfg, "prepare")["task_id"]
    check = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    calls = []

    def read(directory):
        calls.append("report")
        return SAMPLE

    def observe(target):
        calls.append("agent")
        return "reachable"

    monkeypatch.setattr(offline, "read_report", read)
    monkeypatch.setattr(offline_target, "check", observe)

    def issue(agent=False, **opts):
        return offline_grant.Grant.issue(
            cfg, contact, check if agent else report, fingerprint=PIN, agent=agent, **opts
        )

    def ask(grant, op="request", peer="mini", task=None, enqueue=None):
        return grant.perform(peer, op, task or grant.task_id, until=clock.mono + 8, enqueue=enqueue)

    return SimpleNamespace(
        cfg=cfg,
        contact=contact,
        clock=clock,
        online=online,
        calls=calls,
        report=report,
        check=check,
        issue=issue,
        ask=ask,
    )


@pytest.mark.parametrize("agent", [False, True])
def test_local_decision_is_distinct_from_every_peer_permission(local, agent):
    s = local
    p = "agent-" if agent else ""
    for flags in ({"confirm_run": 1}, {"allow_run": True, "confirm_run": True}):
        with pytest.raises(ValueError):
            s.issue(agent, **flags)
    for flags in ({}, {"allow_cancel": True}, {"allow_run": True}):
        with pytest.raises(ValueError):
            s.ask(s.issue(agent, **flags), p + "request")
    grant = s.issue(agent, confirm_run=True)
    assert grant.permissions == {p + "show", p + "request"}
    assert grant.pending is None
    for op in (p + "run", p + "cancel", p + "approve", "request" if agent else "agent-request"):
        with pytest.raises(ValueError):
            s.ask(grant, op)
    with pytest.raises(ValueError):
        s.ask(grant, p + "request", peer="other")
    with pytest.raises(ValueError):
        s.ask(grant, p + "request", task="ff" * 16)
    assert grant.pending is None
    ack = s.ask(grant, p + "request")
    assert ack == s.ask(grant, p + "show") | {"confirmation": "requested"}
    assert ack["state"] == "prepared" and "agent" not in ack and not s.calls
    req = grant.pending
    assert req.peer == "mini" and req.computer == "home" and req.task_id == grant.task_id
    assert req.alias == (ALIAS if agent else None)
    # A new connection can read the original ID, not extend the decision window.
    s.clock.mono += 10
    s.clock.utc += 10
    s.clock.tick += 10
    with pytest.raises(ValueError):
        s.ask(grant, p + "request")
    assert grant.pending is req
    for invalid in (
        None,
        replace(req, peer="other"),
        replace(req),
        replace(req, task_id="ff" * 16),
    ):
        with pytest.raises(ValueError):
            grant.decide(invalid, approve=True)
    for bad in (1, "yes", None):
        with pytest.raises(ValueError):
            grant.decide(req, approve=bad)
    assert not s.calls
    done = grant.decide(req, approve=True)
    assert grant.pending is None
    assert done["state"] == "succeeded"
    assert done["result"] == ({"endpoint": "reachable", "model": "unverified"} if agent else SAMPLE)
    assert s.ask(grant, p + "show") == done
    with pytest.raises(ValueError):
        grant.decide(req, approve=True)
    with pytest.raises(ValueError):
        s.ask(grant, p + "run")
    assert s.calls == ["agent" if agent else "report"]


@pytest.mark.parametrize(
    "event",
    [
        "deny",
        "expiry",
        "suspend",
        "close",
        "replace",
        "disable",
        "cancel",
        "peer",
        "profile",
        "backward",
        "short-share",
        "short-task",
    ],
)
def test_decision_can_only_reduce_existing_authority(local, event):
    s = local
    agent = event == "profile"
    p = "agent-" if agent else ""
    if event == "short-task":
        s.check = offline_agent.execute(s.cfg, "prepare", alias=ALIAS, ttl=2)["task_id"]
        grant = offline_grant.Grant.issue(
            s.cfg, s.contact, s.check, fingerprint=PIN, confirm_run=True, agent=True
        )
        p = "agent-"
    else:
        grant = s.issue(
            agent, confirm_run=True, allow_cancel=True, ttl=2 if event == "short-share" else 60
        )
    s.ask(grant, p + "request")
    req = grant.pending
    if event == "deny":
        assert grant.decide(req, approve=False) is None
        assert s.ask(grant, "show")["state"] == "prepared"
        with pytest.raises(ValueError):
            s.ask(grant)
    if event in ("expiry", "short-share", "short-task"):
        shift = 30 if event == "expiry" else 2
        s.clock.utc += shift
        s.clock.mono += shift
        s.clock.tick += shift
    if event == "suspend":
        s.clock.tick += 31
    if event == "close":
        grant.close()
    if event == "replace":
        other = s.issue(confirm_run=True, ttl=60)
        s.ask(other)
        with pytest.raises(ValueError):
            other.decide(req, approve=True)
    if event == "disable":
        offline.execute(s.cfg, "disable")
        offline.execute(s.cfg, "enable")
    if event == "cancel":
        assert s.ask(grant, "cancel")["state"] == "cancelled"
    if event == "peer":
        s.online[0] = False
    if event == "profile":
        settings(s.cfg, allow=False)
    if event == "backward":
        s.clock.utc -= 1
    try:
        outcome = grant.decide(req, approve=True)
    except ValueError:
        pass
    else:
        assert outcome["state"] == "cancelled"
    assert not s.calls
    assert grant.pending is None
    with pytest.raises(ValueError):
        grant.decide(req, approve=True)


def test_lost_request_reply_does_not_authorize_or_repeat(local):
    s = local
    grant = s.issue(confirm_run=True)

    def lost(_):
        raise ValueError("lost reply")

    with pytest.raises(ValueError, match="lost reply"):
        s.ask(grant, enqueue=lost)
    assert not s.calls and s.ask(grant, "show")["state"] == "prepared"
    req = grant.pending
    assert req is not None

    def answer(_):
        try:
            return grant.decide(req, approve=True)["state"]
        except ValueError:
            return "refused"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(answer, range(2))) == ["refused", "succeeded"]
    # Closing and re-opening never replays the decision.
    grant.close()
    other = s.issue()
    assert s.ask(other, "show")["result"] == SAMPLE
    assert s.calls == ["report"]


def test_elapsed_reset_during_review_fences_permission_even_if_time_recovers(local):
    s = local
    grant = s.issue(confirm_run=True)
    s.clock.tick += 3
    s.clock.mono += 3
    s.clock.utc += 3
    s.ask(grant)
    req = grant.pending
    s.clock.tick -= 1
    assert not grant.decision_live(req)
    s.clock.tick += 1
    grant.persist_reset()
    assert not offline.execute(s.cfg, "status")["enabled"]
    assert not s.calls


@pytest.mark.parametrize("event", ["local_cancel", "peer_cancel"])
def test_prompt_disappears_after_an_independent_decision(local, event):
    s = local
    grant = s.issue(confirm_run=True, allow_cancel=True)
    s.ask(grant)
    pending = grant.pending
    if event == "peer_cancel":
        s.ask(grant, "cancel")
    else:
        offline.execute(s.cfg, "cancel", task_id=s.report)
    grant.refresh()
    assert not grant.decision_live(pending)
    assert grant.live()
    assert s.ask(grant, "show")["state"] == "cancelled"
    assert not s.calls
