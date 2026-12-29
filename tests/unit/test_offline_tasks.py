"""An offline task never becomes a second, less restricted connector protocol."""

import json
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from fakes.offline import SAMPLE, TOKEN, enrolled, report

START = 1_798_000_000


@pytest.fixture
def local(tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    cfg = enrolled(tmp_path)
    clock = [START]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    monkeypatch.setattr("acp_gateway.connectors.offline_clock._elapsed_ns", lambda: 10**12)

    def op(command, task_id=None, *, ttl=None):
        return offline.execute(cfg, command, task_id=task_id, ttl=ttl)

    return cfg, op, clock


def test_defaults_and_boundaries(local, tmp_path):
    _cfg, op, clock = local
    with pytest.raises(ValueError):
        op("run", "0" * 32)
    assert not (tmp_path / "data" / "offline").exists()
    for bad in [True, 0, -1, 86401, "1", float("nan")]:
        with pytest.raises(ValueError):
            op("enable", ttl=bad)
    first = op("enable", ttl=60)
    assert first["expires_at"] == START + 60
    clock[0] += 10
    assert op("enable", ttl=3600)["expires_at"] == START + 60
    for bad in [True, 0, -1, 901, 10**24]:
        with pytest.raises(ValueError):
            op("prepare", ttl=bad)
    for operation, task in [
        ("launch", None),
        ("prepare", "a" * 32),
        ("run", None),
        ("show", "../x"),
        ("run", "z" * 32),
        ("run", "a" * 32),
    ]:
        with pytest.raises(ValueError):
            op(operation, task)
    task = op("prepare")
    assert task["created_at"] == START + 10 and task["expires_at"] == START + 60
    clock[0] = START + 60
    assert op("status")["enabled"] is False
    with pytest.raises(ValueError):
        op("prepare")
    op("enable")
    assert op("run", task["task_id"])["state"] == "expired"


def test_revoke_expires_never_resurrects_prepared_task(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    job = op("prepare")["task_id"]
    op("disable")
    assert not op("status")["enabled"]
    with pytest.raises(ValueError):
        op("run", job)
    op("enable")
    report(tmp_path)
    assert op("run", job)["state"] == "cancelled"
    second = op("prepare")["task_id"]
    assert second != job and op("run", second)["state"] == "succeeded"


def test_deadline_is_exclusive_result_has_own_expiry(local, tmp_path):
    _cfg, op, clock = local
    op("enable", ttl=60)
    first = op("prepare", ttl=10)["task_id"]
    late = op("prepare", ttl=10)["task_id"]
    report(tmp_path)
    clock[0] += 9
    done = op("run", first)
    assert done["result"] == SAMPLE
    clock[0] += 1
    assert op("run", late)["state"] == "expired"
    clock[0] = START + 61
    assert not op("status")["enabled"]
    assert op("show", first) == done
    assert len(op("results")["tasks"]) == 2
    clock[0] = START + 10 + 86400
    assert op("results")["tasks"] == []
    with pytest.raises(ValueError):
        op("run", first)
    assert TOKEN.encode() not in (tmp_path / "data" / "offline" / "tasks.db").read_bytes()


def test_clock_fails_closed_even_after_reopening_and_disable_still_works(local, tmp_path):
    _cfg, op, clock = local
    op("enable")
    job = op("prepare", ttl=20)["task_id"]
    report(tmp_path)
    clock[0] += 15
    op("status")
    clock[0] -= 10
    for cmd, task in [("prepare", None), ("run", job), ("enable", None)]:
        with pytest.raises(ValueError, match="clock"):
            op(cmd, task)
    op("disable")
    clock[0] = START + 16
    op("enable")
    assert op("run", job)["state"] == "cancelled"


def test_corrupt_storage_is_not_recreated(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    op("prepare")
    root = tmp_path / "data" / "offline"
    db = root / "tasks.db"
    db.rename(root / "old.db")
    for action in ("enable", "prepare", "list"):
        with pytest.raises(ValueError):
            op(action)
    assert not db.exists()
    db.touch(mode=0o600)
    db.write_bytes(b"malformed-not-a-sqlite-file")
    with pytest.raises(ValueError):
        op("enable")
    assert db.read_bytes() == b"malformed-not-a-sqlite-file"


def test_enrollment_bound_to_token_url_and_pc_even_when_identity_is_reused(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    task = op("prepare")["task_id"]
    report(tmp_path)
    done = op("run", task)
    setup = tmp_path / "setup.json"
    initial = setup.read_text(encoding="utf-8")
    for k, v in [("dispatcher_url", "wss://another.example.org/connect"), ("computer_id", "other")]:
        replaced = json.loads(initial)
        replaced["connection"][k] = v
        setup.write_text(json.dumps(replaced), encoding="utf-8")
        with pytest.raises(ValueError):
            op("show", task)
        with pytest.raises(ValueError):
            op("enable")
    setup.write_text(initial, encoding="utf-8")
    assert op("show", task) == done
    key = tmp_path / "computer.key"
    key.write_text("acpc_" + "B" * 43, encoding="ascii")
    for action in ("list", "results", "prepare", "enable"):
        with pytest.raises(ValueError):
            op(action)
    key.unlink()
    op("disable")
    key.touch(mode=0o600)
    key.write_text("acpc_" + "B" * 43, encoding="ascii")
    op("enable")
    assert not op("list")["tasks"]
    with pytest.raises(ValueError):
        op("show", task)


def test_refuse_new_leaf_unpaired_machine_and_relay(tmp_path):
    from acp_gateway.connectors.offline import execute

    cfg = enrolled(tmp_path, relay=True)
    with pytest.raises(ValueError, match="relay"):
        execute(cfg, "enable")
    cfg = enrolled(tmp_path)
    (tmp_path / "setup.json").unlink()
    with pytest.raises(ValueError):
        execute(cfg, "enable")
    assert not (tmp_path / "data" / "offline").exists()


def test_bound_capacity_never_evicts_an_unexpired_reservation(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _cfg, op, clock = local
    monkeypatch.setattr(offline, "MAX_TASKS", 1)
    op("enable")
    current = op("prepare", ttl=20)["task_id"]
    with pytest.raises(ValueError, match="full"):
        op("prepare")
    report(tmp_path)
    done = op("run", current)
    with pytest.raises(ValueError, match="full"):
        op("prepare")
    assert op("show", current) == done
    clock[0] += 86401
    op("enable")
    assert op("prepare")["task_id"] != current


def test_simultaneous_copies_admitted_once(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _cfg, op, _clock = local
    op("enable")
    job = op("prepare")["task_id"]
    starts = []
    active = threading.Event()
    release = threading.Event()

    def hold(*a):
        starts.append(1)
        active.set()
        assert release.wait(25)
        return SAMPLE

    monkeypatch.setattr(offline, "read_report", hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(op, "run", job)
        try:
            assert active.wait(20)
            with pytest.raises(ValueError, match="busy"):
                pool.submit(op, "run", job).result(timeout=15)
        finally:
            release.set()
        completed = first.result(timeout=10)
    assert op("run", job) == completed
    assert len(starts) == 1


def test_busy_sqlite_or_failed_commit_blocks_reader(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _cfg, op, _clock = local
    op("enable")
    job = op("prepare")["task_id"]
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("uncommitted admission"))
    with closing(
        sqlite3.connect(tmp_path / "data" / "offline" / "tasks.db", isolation_level=None)
    ) as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError):
            op("run", job)
        conn.rollback()
        # Real competing read transaction allows an update, but prevents committing.
        conn.execute("BEGIN")
        conn.execute("SELECT * FROM sqlite_schema").fetchall()
        with pytest.raises(ValueError):
            op("run", job)
        conn.rollback()
    assert op("show", job)["state"] == "prepared"


def test_clock_advances_before_effect(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _cfg, op, _clock = local
    op("enable")
    job = op("prepare", ttl=10)["task_id"]
    times = iter([START, START + 10])
    monkeypatch.setattr(offline, "now", lambda: next(times, START + 10))
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("too late"))
    assert op("run", job)["state"] == "expired"


def test_invalid_report_is_terminal_and_cannot_leak_text(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    job = op("prepare")["task_id"]
    report(tmp_path, b'{"api_key":"never-include-this"}')
    failed = op("run", job)
    assert failed["state"] == "failed" and "result" not in failed
    assert "never-include-this" not in str(failed)
    report(tmp_path)
    assert op("run", job) == failed
    assert b"never-include-this" not in (tmp_path / "data" / "offline" / "tasks.db").read_bytes()


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\xff",
        b"[]",
        b"null",
        b"{}",
        b'{"failed":0,"passed":1,"skipped":0,"passed":1}',
        b'{"failed":0,"passed":1,"skipped":0,"extra":"private"}',
        b'{"failed":true,"passed":0,"skipped":0}',
        b'{"failed":-1,"passed":0,"skipped":0}',
        b'{"failed":1.1,"passed":0,"skipped":0}',
        b'{"failed":1e70,"passed":0,"skipped":0}',
        b'{"failed":10000000000,"passed":0,"skipped":0}',
        b" " * 8192 + json.dumps(SAMPLE).encode(),
    ],
)
def test_fixed_report_schema_rejects_untrusted_data(tmp_path, bad):
    from acp_gateway.connectors.offline_storage import read_report

    directory = tmp_path / "data" / "offline"
    directory.mkdir(mode=0o700, parents=True)
    report(tmp_path, bad)
    with pytest.raises(ValueError):
        read_report(directory)


def test_hardlinked_report_cannot_be_read(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    job = op("prepare")["task_id"]
    src = report(tmp_path)
    (tmp_path / "other").hardlink_to(src)
    assert op("run", job)["state"] == "failed"


@pytest.mark.skipif(os.name != "posix", reason="POSIX special files and modes")
def test_fifo_links_and_public_permissions(local, tmp_path):
    _cfg, op, _clock = local
    op("enable")
    root = tmp_path / "data" / "offline"
    file = root / "test-report.json"
    elsewhere = tmp_path / "private.json"
    elsewhere.write_text(json.dumps(SAMPLE))
    elsewhere.chmod(0o600)
    for case in ("fifo", "symlink", "public"):
        if case == "fifo":
            os.mkfifo(file, 0o600)
        elif case == "symlink":
            file.symlink_to(elsewhere)
        else:
            report(tmp_path).chmod(0o644)
        assert op("run", op("prepare")["task_id"])["state"] == "failed"
        file.unlink()
    root.chmod(0o755)
    with pytest.raises(ValueError):
        op("prepare")
    root.chmod(0o700)
    db = root / "tasks.db"
    (root / "tasks.db-journal").symlink_to(elsewhere)
    with pytest.raises(ValueError):
        op("prepare")
    (root / "tasks.db-journal").unlink()
    (tmp_path / "copy").hardlink_to(db)
    with pytest.raises(ValueError):
        op("enable")


@pytest.mark.parametrize("event", ["started", "cancelled", "disabled"])
def test_restore_of_older_database_never_revives_spent_authority(local, tmp_path, event):
    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    report(tmp_path)
    root = tmp_path / "data" / "offline"
    db = root / "tasks.db"
    previous = db.read_bytes()
    if event == "started":
        assert op("run", job)["state"] == "succeeded"
    elif event == "disabled":
        op("disable")
    else:
        op("cancel", job)
    db.write_bytes(previous)
    with pytest.raises(ValueError, match="journal"):
        op("run", job)


def test_empty_guard_cannot_be_reinitialized_with_a_live_database(local, tmp_path):
    _, op, _ = local
    op("enable")
    task = op("prepare")["task_id"]
    report(tmp_path)
    (tmp_path / "data" / "offline" / "tasks.lock").write_bytes(b"")
    for action, ident in [("enable", None), ("run", task)]:
        with pytest.raises(ValueError, match="journal"):
            op(action, ident)


def test_recheck_pairing_after_acquiring_the_store(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    report(tmp_path)
    old = offline._advance

    def rotate(*args):
        old(*args)
        (tmp_path / "computer.key").write_text("acpc_" + "A" * 43, encoding="ascii")

    monkeypatch.setattr(offline, "_advance", rotate)
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("rotated owner"))
    with pytest.raises(ValueError, match="enrollment"):
        op("run", job)


def test_journal_counts_are_a_strict_allowlist_even_if_storage_is_damaged(local, tmp_path):
    _, op, _ = local
    op("enable")
    task = op("prepare")["task_id"]
    report(tmp_path)
    op("run", task)
    db = tmp_path / "data" / "offline" / "tasks.db"
    with closing(sqlite3.connect(db, isolation_level=None)) as c:
        c.execute("PRAGMA ignore_check_constraints=ON")
        c.execute("UPDATE tasks SET passed='not-for-output' WHERE id=?", (task,))
    with pytest.raises(ValueError, match="journal"):
        op("results")


def test_crash_between_database_commit_and_guard_write(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline, offline_storage

    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("unconfirmed admission"))

    def fail(*_):
        raise OSError("no space left")

    with monkeypatch.context() as patch:
        patch.setattr(offline_storage, "_write_witness", fail)
        with pytest.raises(ValueError, match="journal"):
            op("run", job)
    # Durable admission, no outcome. Repair only a single lagging witness.
    assert op("run", job)["state"] == "unknown"
    assert op("show", job)["state"] == "unknown"


def test_replaced_or_truncated_witness_blocks_admission(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline

    _, op, _ = local
    op("enable")
    lock = tmp_path / "data" / "offline" / "tasks.lock"
    old = lock.read_bytes()
    job = op("prepare")["task_id"]
    op("prepare")
    current = lock.read_bytes()
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("journal mismatch"))
    for data in [old, current[:-1], current + b"x", current.replace(b"acpgw", b"wrong")]:
        lock.write_bytes(data)
        with pytest.raises(ValueError, match="journal"):
            op("run", job)
    lock.write_bytes(current)
    assert op("show", job)["state"] == "prepared"


@pytest.mark.skipif(os.name != "nt", reason="Windows private ACL")
def test_windows_acl_denial_prevents_journal_access_and_report_read(local, tmp_path, monkeypatch):
    from acp_gateway import windows_acl

    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    path = report(tmp_path)
    denied = [path]

    def reject(files, **_):
        if denied[0] in files:
            raise ValueError("untrusted DACL")

    monkeypatch.setattr(windows_acl, "check_private_paths", reject)
    assert op("run", job)["state"] == "failed"
    denied[0] = path.parent / "tasks.db"
    with pytest.raises(ValueError, match="DACL"):
        op("prepare")


def test_token_rotation_at_admission_leaves_no_permission_to_read(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline, offline_storage

    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    original = offline_storage._write_witness

    def change_key(*args):
        original(*args)
        (tmp_path / "computer.key").write_text("acpc_" + "C" * 43, encoding="ascii")

    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("credential retired"))
    with monkeypatch.context() as patch:
        patch.setattr(offline_storage, "_write_witness", change_key)
        with pytest.raises(ValueError, match="enrollment"):
            op("run", job)
    (tmp_path / "computer.key").write_text(TOKEN, encoding="ascii")
    assert op("run", job)["state"] == "unknown"


def test_invalid_clock_cannot_poison_revocation_or_create_an_unprintable_deadline(local):
    _, op, clock = local
    op("enable")
    task = op("prepare")["task_id"]
    clock[0] = 253402300800
    assert not op("disable")["enabled"]
    clock[0] = START + 10
    op("enable")
    assert op("run", task)["state"] == "cancelled"
    clock[0] = 253402300799
    with pytest.raises(ValueError, match="clock"):
        op("enable", ttl=60)


def test_divergent_database_cannot_match_a_later_revocation(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline, offline_storage

    _, op, _ = local
    op("enable")
    job = op("prepare")["task_id"]
    db = tmp_path / "data" / "offline" / "tasks.db"
    first = db.read_bytes()

    def interrupt(*_):
        raise OSError("marker not persisted")

    with monkeypatch.context() as patch:
        patch.setattr(offline_storage, "_write_witness", interrupt)
        with pytest.raises(ValueError, match="journal"):
            op("prepare")
    fork = db.read_bytes()
    assert first != fork
    db.write_bytes(first)
    assert not op("disable")["enabled"]
    db.write_bytes(fork)
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("revocation bypassed"))
    with pytest.raises(ValueError, match="journal"):
        op("run", job)


def test_failed_initialization_never_publishes_a_broken_directory(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline_storage

    _, op, _ = local

    def interrupt(*args, **kwargs):
        raise sqlite3.OperationalError("low disk space")

    with monkeypatch.context() as patch:
        patch.setattr(offline_storage.sqlite3, "connect", interrupt)
        with pytest.raises(ValueError, match="journal"):
            op("enable")
    assert not (tmp_path / "data" / "offline").exists()
    assert op("enable")["enabled"]
    assert op("prepare")["state"] == "prepared"


def test_existing_empty_directory_is_not_treated_as_a_fresh_store(local, tmp_path):
    _, op, _ = local
    root = tmp_path / "data" / "offline"
    root.mkdir(mode=0o700)
    with pytest.raises(ValueError):
        op("enable")
    assert not list(root.iterdir())


def test_report_crash_after_observed_time_does_not_restore_another_task(local, monkeypatch):
    from acp_gateway.connectors import offline

    _cfg, op, _clock = local
    op("enable")
    first = op("prepare", ttl=15)["task_id"]
    other = op("prepare", ttl=1)["task_id"]
    times = iter([START, START + 1, START + 1, START])

    def stop(*args):
        raise SystemExit

    monkeypatch.setattr(offline, "now", lambda: next(times, START + 1))
    monkeypatch.setattr(offline, "read_report", stop)
    with pytest.raises(SystemExit):
        op("run", first)
    with pytest.raises(ValueError, match="clock"):
        op("show", other)
    assert op("show", other)["state"] == "expired"
    assert op("show", first)["state"] == "unknown"


@pytest.mark.parametrize("event", ["deadline", "permission"])
def test_report_rechecks_at_a_clock_checkpoint(local, monkeypatch, event):
    from acp_gateway.connectors import offline

    cfg, op, clock = local
    op("enable")
    job = op("prepare", ttl=2)["task_id"]
    advance = offline._advance
    changes = []

    def after(db, t):
        advance(db, t)
        changes.append(t)
        if t == START:
            clock[0] = START + 1
        elif t == START + 1:
            if event == "permission":
                (cfg.config_path.parent / "computer.key").write_text(
                    "acpc_" + "A" * 43, encoding="ascii"
                )
            else:
                clock[0] = START + 2

    monkeypatch.setattr(offline, "_advance", after)
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("late or unauthorized read"))
    if event == "deadline":
        assert op("run", job)["state"] == "expired"
    else:
        with pytest.raises(ValueError):
            op("run", job)
    assert changes[:2] == [START, START + 1]
