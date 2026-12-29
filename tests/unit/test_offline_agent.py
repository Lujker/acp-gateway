"""One owner-confirmed profile, one attempt, independent of every test report."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from acp_gateway.config import Settings, load_config
from acp_gateway.connectors import offline
from acp_gateway.connectors.offline_publication import delivery
from acp_gateway.connectors.offline_storage import journal
from fakes.offline import TOKEN
from fakes.offline_agent import ALIAS, BACKEND, PIN, SECRET_NAME, settings, setup

START = 1_798_000_000


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = setup(tmp_path)
    clock = [START]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    monkeypatch.setattr("acp_gateway.connectors.offline_clock._elapsed_ns", lambda: 10**12)
    offline.execute(cfg, "enable")
    return cfg, clock


def test_separate_check_permission_exactly_named_and_no_transit(tmp_path):
    assert not Settings().connector.offline_agent_checks
    for bad in (
        ["bad-alias"],
        ["x", "x"],
        ["X"],
        "home",
        [""],
        [True],
        [f"p{i}" for i in range(17)],
    ):
        with pytest.raises(ValueError):
            Settings(connector={"offline_agent_checks": bad})
    from fakes.offline import enrolled

    mesh = enrolled(tmp_path, relay=True).settings.connector.mesh
    with pytest.raises(ValueError, match="relay_only"):
        Settings(connector={"mesh": mesh, "offline_agent_checks": ["lab"]})


def test_denies_unsafe_endpoint_unsupported_kind_and_extra_options(local, monkeypatch):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, _ = local
    monkeypatch.setattr(offline_target, "check", lambda *_: pytest.fail("unexpected network"))
    for bad in (
        {"url": "wss://localhost:3/acp"},
        {"url": "wss://cloud.example.org:9/acp"},
        {"url": "wss://192.168.10.11:9/acp"},
        {"url": "wss://127.0.0.1:3/acp?q=unsafe"},
        {"url": "wss://127.0.0.1:3/acp#x"},
        {"url": "ws://127.0.0.1:2/acp", "tls_fingerprint": None},
        {"url": "wss://127.0.0.1:2/acp", "tls_fingerprint": None},
        {"kind": "generic", "url": "wss://127.0.0.1:2/acp", "tls_fingerprint": PIN},
    ):
        update = settings(cfg, agent=cfg.settings.agents[0].model_dump(mode="json") | bad)
        with pytest.raises(ValueError):
            a.execute(update, "prepare", alias=ALIAS)
    settings(cfg, agent=cfg.settings.agents[0].model_dump(mode="json"), allow=False)
    with pytest.raises(ValueError):
        a.execute(cfg, "prepare", alias=ALIAS)
    cfg = settings(cfg)
    for command, kwargs in [
        ("launch", {}),
        ("prepare", {"alias": "other"}),
        ("show", {"task_id": "../bad"}),
        ("run", {"alias": ALIAS, "task_id": "a" * 32}),
        ("list", {"task_id": "a" * 32}),
        ("queue", {"task_id": "a" * 32}),
        ("prepare", {"alias": ALIAS, "task_id": "a" * 32}),
        ("cancel", {"ttl": 3, "task_id": "a" * 32}),
    ]:
        with pytest.raises(ValueError):
            a.execute(cfg, command, **kwargs)
    for ttl in (True, "1", 0, -1, 901):
        with pytest.raises(ValueError):
            a.execute(cfg, "prepare", alias=ALIAS, ttl=ttl)
    assert a.execute(cfg, "list") == {"tasks": []}


@pytest.mark.parametrize("outcome", ["reachable", "auth-required", "incompatible", "unavailable"])
def test_observation_is_separate_from_model_readiness_and_terminal(local, monkeypatch, outcome):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, clock = local
    observations = []

    def probe(target):
        assert BACKEND not in repr(target)
        observations.append(1)
        return outcome

    monkeypatch.setattr(offline_target, "check", probe)
    job = a.execute(cfg, "prepare", alias=ALIAS)
    assert job["agent"] == ALIAS and job["action"] == "agent-check"
    assert job["state"] == "prepared" and job["expires_at"] == START + 120
    key = job["task_id"]
    result = a.execute(cfg, "run", task_id=key)
    assert result["state"] == ("succeeded" if outcome == "reachable" else "failed")
    assert result["result"] == {"endpoint": outcome, "model": "unverified"}
    clock[0] += 200
    restored = load_config(cfg.config_path, cfg.env_file)
    for command in ("show", "run", "cancel"):
        assert a.execute(restored, command, task_id=key) == result
    assert a.execute(restored, "list") == {"tasks": [result]}
    assert observations == [1]
    raw = (cfg.settings.resolved_data_dir() / "offline" / "tasks.db").read_bytes()
    for needle in (TOKEN, BACKEND, SECRET_NAME, PIN, "private-agent-folder", "127.0.0.1"):
        assert needle not in json.dumps(result) and needle.encode() not in raw
    for command in ("show", "cancel", "run", "queue"):
        with pytest.raises(ValueError):
            offline.execute(cfg, command, task_id=key)
    with pytest.raises(ValueError):
        delivery(cfg, "publish", key)
    report = offline.execute(cfg, "prepare")["task_id"]
    with pytest.raises(ValueError):
        a.execute(cfg, "run", task_id=report)


def test_same_alias_with_changed_profile_credentials_or_permission_is_not_the_same(
    local, monkeypatch
):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, _ = local
    monkeypatch.setattr(offline_target, "check", lambda *_: pytest.fail("changed destination"))
    key = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    for change in (
        {"url": "wss://127.0.0.1:4040/acp"},
        {"tls_fingerprint": "A1" * 32},
        {"default_cwd": "/different"},
    ):
        settings(cfg, agent=cfg.settings.agents[0].model_dump(mode="json") | change)
        with pytest.raises(ValueError):
            a.execute(cfg, "run", task_id=key)
    settings(cfg, agent=cfg.settings.agents[0].model_dump(mode="json"), allow=False)
    with pytest.raises(ValueError):
        a.execute(cfg, "run", task_id=key)
    settings(cfg)
    cfg.env_file.write_text(f"{SECRET_NAME}=rotated-credential\n", encoding="utf-8")
    with pytest.raises(ValueError):
        a.execute(cfg, "run", task_id=key)
    assert a.execute(cfg, "cancel", task_id=key)["state"] == "cancelled"


def test_recheck_durable_checkpoint_and_no_replay_after_abrupt_exit(local, monkeypatch):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_storage, offline_target

    cfg, _ = local

    def forbidden(*args):
        pytest.fail("late opt out ignored")

    monkeypatch.setattr(offline_target, "check", forbidden)
    key = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    old = offline_storage._Journal.commit

    def commit(db):
        old(db)
        if (
            db.execute("SELECT state FROM offline_agent_checks WHERE id=?", (key,)).fetchone()[0]
            == "unknown"
        ):
            settings(cfg, allow=False)

    monkeypatch.setattr(offline_storage._Journal, "commit", commit)
    with pytest.raises(ValueError):
        a.execute(cfg, "run", task_id=key)
    monkeypatch.setattr(offline_storage._Journal, "commit", old)
    settings(cfg)
    assert a.execute(cfg, "run", task_id=key)["state"] == "unknown"
    key = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    calls = []

    def crash(target):
        calls.append(1)
        raise SystemExit

    monkeypatch.setattr(offline_target, "check", crash)
    with pytest.raises(SystemExit):
        a.execute(cfg, "run", task_id=key)
    assert a.execute(cfg, "run", task_id=key)["state"] == "unknown"
    assert calls == [1]


def test_busy_agent_does_not_hold_journal_and_never_admits_twice(local, monkeypatch):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, clock = local
    entered, release = threading.Event(), threading.Event()
    calls = []

    def wait(target):
        calls.append(1)
        entered.set()
        assert release.wait(25)
        return "reachable"

    monkeypatch.setattr(offline_target, "check", wait)
    key = a.execute(cfg, "prepare", alias=ALIAS, ttl=2)["task_id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(a.execute, cfg, "run", task_id=key)
        try:
            assert entered.wait(12)
            assert a.execute(cfg, "run", task_id=key)["state"] == "unknown"
            assert a.execute(cfg, "cancel", task_id=key)["state"] == "unknown"
            clock[0] += 4
        finally:
            release.set()
        result = running.result(12)
    assert result["state"] == "succeeded" and result["updated_at"] == clock[0] and calls == [1]


def test_expiry_cleanup_legacy_disable_and_capacity_are_independent(local, monkeypatch):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, clock = local
    monkeypatch.setattr(offline_target, "check", lambda *_: pytest.fail("no permission"))
    monkeypatch.setattr(a, "MAX_CHECKS", 2)
    first, second = [a.execute(cfg, "prepare", alias=ALIAS, ttl=t)["task_id"] for t in (2, 25)]
    with pytest.raises(ValueError, match="full"):
        a.execute(cfg, "prepare", alias=ALIAS)
    clock[0] += 2
    assert a.execute(cfg, "run", task_id=first)["state"] == "expired"
    clock[0] -= 1
    with pytest.raises(ValueError):
        a.execute(cfg, "show", task_id=first)
    clock[0] += 1
    offline.execute(cfg, "disable")
    offline.execute(cfg, "enable")
    assert a.execute(cfg, "run", task_id=second)["state"] == "cancelled"
    clock[0] += 86400
    offline.execute(cfg, "status")
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        assert db.execute("SELECT count(*) FROM offline_agent_checks").fetchone()[0] == 0


@pytest.mark.parametrize("advance", [1, 2])
def test_time_observed_at_admission_survives_abrupt_exit_or_expiry(local, monkeypatch, advance):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, clock = local
    key = a.execute(cfg, "prepare", alias=ALIAS, ttl=2)["task_id"]
    other = a.execute(cfg, "prepare", alias=ALIAS, ttl=1)["task_id"]
    original = a.confirm
    confirmations = []

    def delayed(cfg, row):
        target = original(cfg, row)
        confirmations.append(row["id"])
        if len(confirmations) == 2:
            clock[0] += advance
        return target

    def stop(target):
        if advance >= 2:
            pytest.fail("the last second has passed before the probe")
        raise SystemExit

    monkeypatch.setattr(a, "confirm", delayed)
    monkeypatch.setattr(offline_target, "check", stop)
    if advance == 1:
        with pytest.raises(SystemExit):
            a.execute(cfg, "run", task_id=key)
    else:
        assert a.execute(cfg, "run", task_id=key)["state"] == "expired"
    assert confirmations == [key] * (3 if advance == 1 else 2)
    clock[0] -= advance
    with pytest.raises(ValueError, match="clock"):
        a.execute(cfg, "show", task_id=other)
    clock[0] += advance
    assert a.execute(cfg, "show", task_id=other)["state"] == "expired"
    assert a.execute(cfg, "show", task_id=key)["state"] == (
        "unknown" if advance == 1 else "expired"
    )


@pytest.mark.parametrize("event", ["deadline", "permission", "clock"])
def test_profile_or_deadline_change_while_recording_the_latest_clock(local, monkeypatch, event):
    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target

    cfg, clock = local
    job = a.execute(cfg, "prepare", alias=ALIAS, ttl=2)["task_id"]
    advance = offline._advance
    original = a.confirm
    changes = []

    def before(cfg, row):
        target = original(cfg, row)
        if row["id"] == job and len(changes) == 1:
            clock[0] = START + 1
        return target

    def after(db, t):
        advance(db, t)
        changes.append(t)
        if t == START + 1:
            if event == "permission":
                settings(cfg, allow=False)
            else:
                clock[0] = START + (2 if event == "deadline" else 0)

    def rejected(target):
        pytest.fail("late or unauthorized agent contact")

    monkeypatch.setattr(a, "confirm", before)
    monkeypatch.setattr(offline, "_advance", after)
    monkeypatch.setattr(offline_target, "check", rejected)
    if event == "deadline":
        assert a.execute(cfg, "run", task_id=job)["state"] == "expired"
    else:
        with pytest.raises(ValueError):
            a.execute(cfg, "run", task_id=job)
    assert changes[:2] == [START, START + 1]


@pytest.mark.parametrize("always_busy", [False, True])
def test_busy_after_probe_only_retries_the_result_write(local, monkeypatch, always_busy):
    from contextlib import contextmanager

    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target
    from acp_gateway.connectors.offline_storage import JournalBusy

    cfg, _ = local
    job = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    calls = []
    saves = []

    def run(target):
        calls.append(1)
        return "reachable"

    @contextmanager
    def busy(data):
        if calls:
            saves.append(1)
            assert len(saves) <= 8
            if always_busy or len(saves) <= 2:
                raise JournalBusy("writer active")
        with journal(data) as store:
            yield store

    monkeypatch.setattr(offline_target, "check", run)
    monkeypatch.setattr(a, "journal", busy)
    if always_busy:
        with pytest.raises(JournalBusy):
            a.execute(cfg, "run", task_id=job)
        assert len(saves) > 1
    else:
        result = a.execute(cfg, "run", task_id=job)
        assert result["state"] == "succeeded" and len(saves) == 3
    monkeypatch.setattr(a, "journal", journal)
    state = a.execute(cfg, "run", task_id=job)["state"]
    assert state == ("unknown" if always_busy else "succeeded")
    assert calls == [1]


def test_temporary_journal_contention_preserves_returned_result(local, monkeypatch):
    from contextlib import contextmanager

    from acp_gateway.connectors import offline_agent as a
    from acp_gateway.connectors import offline_target
    from acp_gateway.connectors.offline_storage import JournalBusy

    cfg, _ = local
    job = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    entered, finish, collided, released = [threading.Event() for _ in range(4)]
    calls = []

    def observe(target):
        calls.append(1)
        entered.set()
        assert finish.wait(15)
        return "reachable"

    @contextmanager
    def intercept(data):
        try:
            with journal(data) as store:
                yield store
        except JournalBusy:
            collided.set()
            assert released.wait(15)
            raise

    monkeypatch.setattr(offline_target, "check", observe)
    monkeypatch.setattr(a, "journal", intercept)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(a.execute, cfg, "run", task_id=job)
        try:
            assert entered.wait(15)
            with journal(cfg.settings.resolved_data_dir()):
                finish.set()
                assert collided.wait(12)
        finally:
            finish.set()
            released.set()
        result = future.result(timeout=12)
    assert result["state"] == "succeeded"
    assert a.execute(cfg, "run", task_id=job) == result
    assert calls == [1]
