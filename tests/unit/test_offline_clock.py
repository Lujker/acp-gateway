"""Age limits do not depend on continued contact with a dispatcher or a CLI process."""

import json
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import offline, offline_agent, offline_target
from acp_gateway.connectors.offline_grant import Grant
from acp_gateway.connectors.offline_publication import claim, delivery
from fakes.offline import report
from fakes.offline_agent import ALIAS, setup

NS = 1_000_000_000
UTC = 1_798_000_000
BASE = 765432100 * NS + 42
PIN = "A1:" * 31 + "A1"


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = setup(tmp_path)
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw["connector"].update(offline_worker=True, publish_offline_results=True)
    cfg.config_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(cfg.config_path, cfg.env_file)
    clock = SimpleNamespace(utc=UTC, tick=BASE)
    monkeypatch.setattr(offline, "now", lambda: clock.utc)
    monkeypatch.setattr("acp_gateway.connectors.offline_clock._elapsed_ns", lambda: clock.tick)
    offline.execute(cfg, "enable", ttl=60)
    report(tmp_path)
    return cfg, clock


def report_id(cfg, ttl=3):
    return offline.execute(cfg, "prepare", ttl=ttl)["task_id"]


def offer(cfg, job, **kw):
    name, key = offline._owner(cfg)
    contact = SimpleNamespace(
        computer=name,
        owner=key,
        pin=PIN,
        peer="mini",
        server=True,
        pair=SimpleNamespace(current=lambda: True),
    )
    return Grant.issue(cfg, contact, job, fingerprint=PIN, **kw)


@pytest.mark.parametrize("kind", ["report", "agent", "queue"])
@pytest.mark.parametrize(
    ("seconds", "delta", "expected"),
    [
        (2, 3 * NS - 1, "succeeded"),
        (2, 3 * NS, "cancelled"),
        (2, 4 * NS, "cancelled"),
        (3, NS, "expired"),
    ],
)
def test_first_of_the_two_deadlines_wins_across_reopen(
    local, monkeypatch, kind, seconds, delta, expected
):
    cfg, clock = local
    called = []
    monkeypatch.setattr(
        offline_target, "check", lambda target: called.append("agent") or "reachable"
    )
    original = offline.read_report
    monkeypatch.setattr(
        offline, "read_report", lambda root: called.append("report") or original(root)
    )
    agent = kind == "agent"
    execute = offline_agent.execute if agent else offline.execute
    job = (
        offline_agent.execute(cfg, "prepare", alias=ALIAS, ttl=3)["task_id"]
        if agent
        else report_id(cfg)
    )
    if kind == "queue":
        offline.execute(cfg, "queue", task_id=job)
    clock.utc += seconds
    clock.tick += delta
    reopened = load_config(cfg.config_path, cfg.env_file)
    if kind == "queue":
        ran = offline.drain_one(reopened, offline._owner(reopened), threading.Event())
        assert ran == (expected == "succeeded")
    result = execute(reopened, "run", task_id=job)
    assert result["state"] == expected
    assert result["updated_at"] <= clock.utc
    assert str(BASE) not in json.dumps(result)
    clock.utc += 3
    clock.tick += 3 * NS
    assert execute(cfg, "run", task_id=job) == result
    assert len(called) == int(expected == "succeeded")


def test_issue_clock_starts_at_preparation_and_cannot_outlive_grant(local):
    cfg, clock = local
    clock.tick += 56 * NS
    clock.utc += 12
    state = offline.execute(cfg, "status")
    assert state["expires_at"] == UTC + 60 and state["remaining_seconds"] == 4
    first = report_id(cfg, ttl=3)
    second = report_id(cfg, ttl=30)
    grant = offer(cfg, second, ttl=100)
    clock.tick += 3 * NS - 1
    assert offline.execute(cfg, "run", task_id=first)["state"] == "succeeded"
    assert grant.live()
    clock.tick += NS + 1
    assert not grant.live()
    assert not offline.execute(cfg, "status")["enabled"]
    with pytest.raises(ValueError):
        report_id(cfg)
    with pytest.raises(ValueError):
        offer(cfg, second)
    offline.execute(cfg, "enable")
    assert offline.execute(cfg, "run", task_id=second)["state"] == "cancelled"
    assert offline.execute(cfg, "run", task_id=first)["state"] == "succeeded"


@pytest.mark.parametrize("kind", ["report", "agent"])
def test_elapsed_limit_rechecked_at_the_actual_start(local, monkeypatch, kind):
    cfg, clock = local
    agent = kind == "agent"
    job = (
        offline_agent.execute(cfg, "prepare", alias=ALIAS, ttl=3)["task_id"]
        if agent
        else report_id(cfg)
    )
    execute = offline_agent.execute if agent else offline.execute
    original = offline._confirm
    checks = []

    def slow(*args, **kw):
        current = original(*args, **kw)
        checks.append(1)
        if len(checks) == 2:
            clock.tick += 3 * NS
        return current

    def forbidden(*args):
        pytest.fail("expired after admission")

    monkeypatch.setattr(offline, "_confirm", slow)
    monkeypatch.setattr(offline, "read_report", forbidden)
    monkeypatch.setattr(offline_target, "check", forbidden)
    assert execute(cfg, "run", task_id=job)["state"] == "cancelled"
    assert len(checks) == 2
    assert execute(cfg, "show", task_id=job)["state"] == "cancelled"


def test_elapsed_limit_for_the_foreground_session_itself(local):
    cfg, clock = local
    grant = offer(cfg, report_id(cfg, ttl=20), ttl=3)
    assert grant.live()
    clock.tick += 3 * NS
    assert not grant.live()
    clock.tick -= NS
    assert not grant.live()


@pytest.mark.parametrize("reset", [True, False])
def test_elapsed_and_reset_fence_an_authorized_contact_and_new_actions(local, monkeypatch, reset):
    cfg, clock = local
    owner = offline._owner(cfg)
    keep = report_id(cfg)
    saved = offline.execute(cfg, "run", task_id=keep)
    delivery(cfg, "publish", keep)
    sent = claim(cfg, owner, uuid4(), threading.Event())
    assert sent is not None
    task = report_id(cfg)
    other = report_id(cfg)
    offline.execute(cfg, "queue", task_id=other)
    job = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    grant = offer(cfg, job, agent=True, allow_run=True)
    clock.tick += NS
    assert offline.execute(cfg, "status")["enabled"]
    clock.tick = BASE + (0 if reset else 60 * NS)
    clock.utc += 1
    assert not offline.execute(cfg, "status")["enabled"]
    with pytest.raises(ValueError):
        offline_agent.execute(cfg, "prepare", alias=ALIAS)
    with pytest.raises(ValueError):
        delivery(cfg, "publish", keep)
    with pytest.raises(ValueError):
        grant.perform("mini", "agent-show", job, until=float("inf"))
    offline.execute(cfg, "enable")
    assert offline.execute(cfg, "show", task_id=task)["state"] == "cancelled"
    assert offline.execute(cfg, "show", task_id=other)["state"] == "cancelled"
    assert offline_agent.execute(cfg, "show", task_id=job)["state"] == "cancelled"
    assert offline.execute(cfg, "show", task_id=keep) == saved
    assert not claim(cfg, owner, uuid4(), threading.Event())
    assert delivery(cfg, "delivery", keep)["delivery"] in {
        "stopped_unconfirmed",
        "expired_unconfirmed",
    }


@pytest.mark.parametrize("bad", [None, True, -1, 1.5, 2**63])
def test_invalid_elapsed_time_blocks_both_actions_but_not_revocation(local, bad):
    cfg, clock = local
    job = report_id(cfg)
    grant = offer(cfg, job)
    clock.tick = bad
    assert not grant.live()
    with pytest.raises(ValueError, match="clock"):
        offline.execute(cfg, "run", task_id=job)
    assert not offline.execute(cfg, "disable")["enabled"]
    clock.tick = BASE + 1
    offline.execute(cfg, "enable")
    assert offline.execute(cfg, "run", task_id=job)["state"] == "cancelled"


@pytest.mark.parametrize("observe", ["status", "agent", "worker", "publisher"])
def test_elapsed_reset_is_durable_even_if_the_wall_clock_also_rolled_back(local, observe):
    cfg, clock = local
    job = report_id(cfg, ttl=60)
    owner = offline._owner(cfg)
    clock.utc = UTC - 1
    clock.tick = NS
    if observe == "worker":
        assert not offline.drain_one(cfg, owner, threading.Event())
    elif observe == "publisher":
        assert claim(cfg, owner, uuid4(), threading.Event()) is None
    else:
        with pytest.raises(ValueError, match="clock"):
            if observe == "status":
                offline.execute(cfg, "status")
            else:
                offline_agent.execute(cfg, "list")
    clock.utc = UTC + 1
    clock.tick = BASE + NS
    assert offline.execute(cfg, "run", task_id=job)["state"] == "cancelled"
    assert not offline.execute(cfg, "status")["enabled"]


def test_rejected_send_must_not_lose_reset_observed_in_callback(local):
    cfg, clock = local
    job = report_id(cfg)
    offline.execute(cfg, "run", task_id=job)
    delivery(cfg, "publish", job)

    def rejected(frame, budget):
        clock.tick = NS
        assert not budget.live()
        clock.tick = BASE
        return False

    owner = offline._owner(cfg)
    assert claim(cfg, owner, uuid4(), threading.Event(), submit=rejected) is None
    assert claim(cfg, owner, uuid4(), threading.Event()) is None
    assert not offline.execute(cfg, "status")["enabled"]


async def test_reset_in_an_idle_share_closes_the_underlying_permission(local, monkeypatch):
    from acp_gateway.connectors import offline_share

    cfg, clock = local
    job = report_id(cfg, ttl=60)
    grant = offer(cfg, job, allow_run=True)

    async def idle():
        pass

    lan = SimpleNamespace(start=idle, close=idle, listening=True)
    listener = SimpleNamespace(lan=lan, current=None, acceptors=set())
    monkeypatch.setattr(offline_share, "_Listener", lambda *_: listener)
    async with offline_share.share(grant, [], 8769):
        clock.tick = NS
        clock.utc -= 1
        assert not grant.live()
        clock.tick = BASE + NS
        clock.utc = UTC + 1
    assert offline.execute(cfg, "run", task_id=job)["state"] == "cancelled"
    assert not offline.execute(cfg, "status")["enabled"]


@pytest.mark.parametrize(
    ("prepare_first", "advance_ns", "expected"),
    [(False, 115 * NS, (5, 5)), (True, 55 * NS, (65, 5)), (True, 60 * NS - 1, (60, 0))],
)
def test_phone_does_not_infer_remaining_time_from_utc(
    local, prepare_first, advance_ns, expected, monkeypatch
):
    import struct

    from acp_gateway.connectors import offline_access, offline_wire

    cfg, clock = local
    offline.execute(cfg, "disable")
    offline.execute(cfg, "enable", ttl=120)
    if prepare_first:
        job = report_id(cfg, ttl=60)
    clock.tick += advance_ns
    clock.utc += 15
    if not prepare_first:
        job = report_id(cfg, ttl=60)
    # No time spent in the new process. Most of the budget may already be gone.
    monkeypatch.setattr("acp_gateway.connectors.offline_grant.monotonic", lambda: 1.0)
    grant = offer(cfg, job, ttl=180, allow_run=True)
    state = offline.execute(cfg, "show", task_id=job)
    packet = offline_wire.request(b"C" * 16, "show", job) + bytes(16)
    frame = offline_access.response(packet, state, b"L" * 16, grant, now=clock.utc)
    assert grant.expires - clock.utc == 105
    assert len(frame) == 115
    assert struct.unpack("!HH", frame[-4:]) == expected
    assert frame[86] == (3 if min(expected) > 0 else 1)
