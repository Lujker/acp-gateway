"""Only private temporary catalogs. V1 had no proof of elapsed time."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from acp_gateway.connectors import offline, offline_agent
from acp_gateway.connectors import offline_storage as storage
from acp_gateway.connectors.offline_publication import delivery
from fakes.offline_agent import setup

T = 1798000000
OLD = [f"{i:032x}" for i in range(10)]


def legacy(tmp_path, monkeypatch, *, extras=True):
    cfg = setup(tmp_path)
    monkeypatch.setattr(offline, "now", lambda: T + 5)
    _, owner = offline._owner(cfg)
    folder = cfg.settings.resolved_data_dir() / "offline"
    folder.mkdir(mode=0o700)
    file = folder / "tasks.db"
    lock = folder / "tasks.lock"
    file.touch(mode=0o600)
    lock.touch(mode=0o600)
    with closing(sqlite3.connect(file)) as db:
        db.executescript(storage._SCHEMA)
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        head = db.execute("SELECT head FROM policy").fetchone()[0]
        lock.write_bytes(b"\x00acpgw-offline-v1:" + head.hex().encode("ascii"))
        db.execute("UPDATE policy SET owner=?,expires=?,last_time=?", (owner, T + 90, T))
        for i, state in enumerate(
            ["prepared", "queued", "unknown", "succeeded", "failed", "failed"]
        ):
            counts = (7, 1, 0) if state == "succeeded" else (None, None, None)
            db.execute(
                "INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",
                (OLD[i], owner, T, T + 70, T, state, *counts),
            )
        if extras:
            # Old optional tables. Recovery must not depend on triggers being installed.
            db.execute("CREATE TABLE task_offer(slot INTEGER PRIMARY KEY,generation BLOB)")
            db.execute("INSERT INTO task_offer VALUES(1,randomblob(16))")
            db.execute(
                "CREATE TABLE offline_agent_checks(id TEXT PRIMARY KEY,owner BLOB,alias TEXT,"
                "binding BLOB,issued INTEGER,deadline INTEGER,changed INTEGER,"
                "state TEXT,endpoint TEXT)"
            )
            for i, state in enumerate(["prepared", "unknown", "succeeded"], start=6):
                db.execute(
                    "INSERT INTO offline_agent_checks VALUES(?,?,?,randomblob(32),?,?,?,?,?)",
                    (OLD[i], owner, "lab", T, T + 70, T, state, "reachable" if i == 8 else None),
                )
            db.execute(
                "CREATE TABLE offline_publication(id TEXT PRIMARY KEY,"
                "until INTEGER,state TEXT,attempted INTEGER,token BLOB)"
            )
            for i, state in enumerate(["queued", "unconfirmed", "delivered"], start=3):
                db.execute(
                    "INSERT INTO offline_publication VALUES(?,?,?,?,?)",
                    (OLD[i], T + 60, state, T, b"t" * 32 if state == "unconfirmed" else None),
                )
        db.commit()
    return cfg, file


@pytest.mark.parametrize("extras", [False, True])
def test_v1_requires_fresh_permission_without_discarding_history(tmp_path, monkeypatch, extras):
    cfg, file = legacy(tmp_path, monkeypatch, extras=extras)
    assert not offline.execute(cfg, "status")["enabled"]
    assert offline.execute(cfg, "show", task_id=OLD[3])["result"]["passed"] == 7
    assert offline.execute(cfg, "show", task_id=OLD[2])["state"] == "unknown"
    with pytest.raises(ValueError):
        offline.execute(cfg, "prepare")
    with closing(sqlite3.connect(file)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        if extras:
            assert db.execute("SELECT count(*) FROM task_offer").fetchone() == (0,)
            assert db.execute(
                "SELECT count(*) FROM offline_publication WHERE token IS NOT NULL"
            ).fetchone() == (0,)
    offline.execute(cfg, "enable")
    for job in OLD[:2]:
        assert offline.execute(cfg, "run", task_id=job)["state"] == "cancelled"
    assert offline.execute(cfg, "run", task_id=OLD[2])["state"] == "unknown"
    assert offline.execute(cfg, "prepare")["state"] == "prepared"
    if extras:
        for i, state in enumerate(["cancelled", "unknown", "succeeded"], start=6):
            assert offline_agent.execute(cfg, "run", task_id=OLD[i])["state"] == state
        for i, state in enumerate(["stopped", "stopped_unconfirmed", "delivered"], start=3):
            assert delivery(cfg, "delivery", OLD[i])["delivery"] == state


def test_v1_interrupted_migration_is_atomic_and_restorable(tmp_path, monkeypatch):
    cfg, file = legacy(tmp_path, monkeypatch)
    original = storage._Journal.commit

    def stop(db):
        if db.execute("PRAGMA user_version").fetchone()[0] == 2:
            raise OSError("write failed")
        original(db)

    with monkeypatch.context() as patch:
        patch.setattr(storage._Journal, "commit", stop)
        with pytest.raises(ValueError):
            offline.execute(cfg, "status")
    with closing(sqlite3.connect(file)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT state FROM tasks WHERE id=?", (OLD[0],)).fetchone() == (
            "prepared",
        )
        assert db.execute("SELECT count(*) FROM task_offer").fetchone() == (1,)
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
    assert not offline.execute(cfg, "status")["enabled"]
    assert offline.execute(cfg, "show", task_id=OLD[3])["result"]["passed"] == 7


def test_crash_after_v2_commit_keeps_old_actions_closed(tmp_path, monkeypatch):
    cfg, _ = legacy(tmp_path, monkeypatch)

    def cut(*_):
        raise OSError("lost writer")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_write_witness", cut)
        with pytest.raises(ValueError):
            offline.execute(cfg, "status")
    assert not offline.execute(cfg, "status")["enabled"]
    assert offline.execute(cfg, "show", task_id=OLD[1])["state"] == "cancelled"
    assert offline.execute(cfg, "show", task_id=OLD[2])["state"] == "unknown"
    assert offline_agent.execute(cfg, "show", task_id=OLD[8])["state"] == "succeeded"


def test_v1_migration_refuses_a_mismatched_marker(tmp_path, monkeypatch):
    cfg, file = legacy(tmp_path, monkeypatch)
    file.with_suffix(".lock").write_bytes(b"incorrect")
    with pytest.raises(ValueError, match="marker"):
        offline.execute(cfg, "status")
    with closing(sqlite3.connect(file)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_crash_between_reset_commit_and_marker_cannot_revive_a_grant(tmp_path, monkeypatch):
    """Only the child observed both clocks roll back. The parent sees normal time."""
    from acp_gateway.connectors import offline_clock
    from fakes.offline import report
    from fakes.offline_agent import ALIAS

    cfg = setup(tmp_path)
    monkeypatch.setattr(offline, "now", lambda: T)
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: 60 * offline_clock.NS)
    offline.execute(cfg, "enable", ttl=120)
    report(tmp_path)
    done = offline.execute(cfg, "prepare")["task_id"]
    saved = offline.execute(cfg, "run", task_id=done)
    assert saved["state"] == "succeeded"
    task = offline.execute(cfg, "prepare")["task_id"]
    check = offline_agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]

    code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from acp_gateway.config import load_config
from acp_gateway.connectors import offline, offline_clock, offline_storage

cfg = load_config(Path(sys.argv[2]), Path(sys.argv[3]))
offline.now = lambda: int(sys.argv[4]) - 1
offline_clock._elapsed_ns = lambda: 1
offline_storage._write_witness = lambda *_: os._exit(38)
offline.execute(cfg, "status")
"""
    source = Path(__file__).resolve().parents[2] / "src"
    exited = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            code,
            str(source),
            str(cfg.config_path),
            str(cfg.env_file),
            str(T),
        ],
        cwd=tmp_path,
        timeout=30,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert exited.returncode == 38, exited.stderr

    assert not offline.execute(cfg, "status")["enabled"]
    assert offline.execute(cfg, "show", task_id=done) == saved
    assert offline.execute(cfg, "enable", ttl=120)["enabled"]
    assert offline.execute(cfg, "run", task_id=task)["state"] == "cancelled"
    assert offline_agent.execute(cfg, "show", task_id=check)["state"] == "cancelled"
    assert offline.execute(cfg, "prepare")["state"] == "prepared"
