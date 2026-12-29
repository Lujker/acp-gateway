"""An agent check is a separate short-lived capability on a confirmed contact."""

import threading
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import offline, offline_target
from acp_gateway.connectors import offline_agent as agent
from acp_gateway.connectors.offline_grant import Grant
from fakes.offline_agent import ALIAS, PIN, settings, setup

CONTACT_PIN = "AA:" * 31 + "AA"


@pytest.fixture
def local(tmp_path):
    cfg = setup(tmp_path)
    offline.execute(cfg, "enable")
    computer, key = offline._owner(cfg)
    contact = SimpleNamespace(
        computer=computer,
        owner=key,
        pin=CONTACT_PIN,
        peer="mini",
        server=True,
        pair=SimpleNamespace(current=lambda: True),
    )
    task = agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]

    def issue(**options):
        return Grant.issue(cfg, contact, task, fingerprint=CONTACT_PIN, agent=True, **options)

    return cfg, contact, task, issue


def request(grant, cmd="agent-show", *, enqueue=None):
    return grant.perform("mini", cmd, grant.task_id, until=monotonic() + 12, enqueue=enqueue)


def test_one_namespace_one_alias_exact_operation_and_unique_generation(local, monkeypatch):
    cfg, contact, task, issue = local
    called = []

    def record(target):
        called.append(1)
        return "reachable"

    monkeypatch.setattr(offline_target, "check", record)
    report = offline.execute(cfg, "prepare")["task_id"]
    with pytest.raises(ValueError):
        Grant.issue(cfg, contact, report, fingerprint=contact.pin, agent=True)
    with pytest.raises(ValueError):
        Grant.issue(cfg, contact, task, fingerprint=contact.pin)
    read = issue()
    assert request(read)["state"] == "prepared"
    assert read.permissions == {"agent-show"}
    for mode in ("agent-run", "show", "run", "agent-cancel", "publish", "cancel", "agent-prepare"):
        with pytest.raises(ValueError):
            request(read, mode)
    execute = issue(allow_run=True)
    with pytest.raises(ValueError):
        request(read)
    for mode in ("run", "agent-cancel"):
        with pytest.raises(ValueError):
            request(execute, mode)
    with pytest.raises(ValueError):
        execute.perform("other", "agent-run", task, until=monotonic() + 12)
    with pytest.raises(ValueError):
        execute.perform("mini", "agent-run", report, until=monotonic() + 12)
    assert not called
    result = request(execute, "agent-run")
    assert result == request(execute) == request(execute, "agent-run")
    assert "agent" not in result and result["result"]["endpoint"] == "reachable"
    assert called == [1]
    with pytest.raises(ValueError):
        issue(allow_run=True)
    assert agent.execute(cfg, "show", task_id=task)["agent"] == ALIAS


def test_cancel_before_check_and_denial_on_profile_replacement(local, monkeypatch):
    cfg, _, task, issue = local
    grant = issue(allow_cancel=True, allow_run=True)
    assert request(grant, "agent-cancel")["state"] == "cancelled"
    assert request(grant, "agent-run")["state"] == "cancelled"
    settings(cfg, changes={"url": "wss://127.0.0.1:42/acp", "tls_fingerprint": PIN})
    sent = []
    with pytest.raises(ValueError):
        request(grant, enqueue=sent.append)
    with pytest.raises(ValueError):
        issue()
    assert not sent and agent.execute(cfg, "show", task_id=task)["state"] == "cancelled"


@pytest.mark.parametrize("change", ["disable", "replace", "remove-check", "pair", "close"])
def test_revoking_during_probe_cannot_return_stale_information(local, monkeypatch, change):
    cfg, contact, task, issue = local
    grant = issue(allow_run=True)
    entered, release = threading.Event(), threading.Event()
    calls, sent = [], []

    def hold(target):
        calls.append(1)
        entered.set()
        assert release.wait(25)
        return "reachable"

    monkeypatch.setattr(offline_target, "check", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request, grant, "agent-run", enqueue=sent.append)
        try:
            assert entered.wait(12)
            if change == "disable":
                offline.execute(cfg, "disable")
                offline.execute(cfg, "enable")
            elif change == "replace":
                issue()
            elif change == "remove-check":
                settings(cfg, allow=False)
            elif change == "pair":
                contact.pair.current = lambda: False
            else:
                grant.close()
        finally:
            release.set()
        with pytest.raises(ValueError):
            future.result(timeout=12)
    assert not sent and calls == [1]
    assert agent.execute(cfg, "run", task_id=task)["state"] in ("unknown", "succeeded")
    assert calls == [1]
