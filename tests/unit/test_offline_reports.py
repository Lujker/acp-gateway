"""Only an authenticated current PC may add immutable, short-lived test counts."""

import json
import sqlite3
import time
from contextlib import closing
from uuid import uuid4

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import protocol
from acp_gateway.storage import DB_FILENAME, Store
from acp_gateway.storage import db as database

ID = "b" * 32
SAMPLE = {"passed": 20, "failed": 1, "skipped": 0}


def payload(now, **changes):
    return (
        dict(
            task_id=ID,
            action="test-report",
            state="succeeded",
            created_at=now - 20,
            expires_at=now + 100,
            updated_at=now - 5,
            result=SAMPLE,
        )
        | changes
    )


def frame(now, epoch, **changes):
    return protocol.OfflineReport(
        epoch=epoch, request=uuid4(), until=now + 120, report=payload(now, **changes)
    )


def test_closed_schema_and_exact_negotiation():
    now = 1_798_000_000
    epoch = uuid4()
    request = frame(now, epoch)
    assert protocol.decode_frame(protocol.encode_frame(request)) == request
    good = protocol.OfflineAck(epoch=epoch, request=request.request, task_id=ID, status="stored")
    assert protocol.decode_frame(protocol.encode_frame(good)) == good
    welcome = {"type": "welcome", "version": 1, "connection_id": str(epoch)}
    assert protocol.decode_frame(json.dumps(welcome | {"offline_results": 1})).offline_results == 1
    for value in (True, False, 1.0, 0, "1", 2):
        with pytest.raises(protocol.ProtocolError):
            protocol.decode_frame(json.dumps(welcome | {"offline_results": value}))
    top = json.loads(request.model_dump_json())
    for bad in (
        {"state": "prepared", "result": None},
        {"state": "queued", "result": None},
        {"action": "model"},
        {"task_id": "a" * 33},
        {"task_id": "A" * 32},
        {"task_id": "0" * 32 + "\n"},
        {"computer": "other"},
        {"owner": "secret"},
        {"raw": "private body"},
        {"created_at": now + 1},
        {"expires_at": now - 20},
        {"expires_at": now + 881},
        {"updated_at": True},
        {"updated_at": 1.0},
        {"updated_at": 2**54},
        {"state": "unknown"},
        {"state": "expired", "result": None},
        {"result": None},
        {"result": {"passed": 0, "failed": 1}},
        {"result": SAMPLE | {"failed": True}},
        {"result": SAMPLE | {"failed": -1}},
        {"result": SAMPLE | {"failed": 1_000_000_001}},
        {"result": SAMPLE | {"secret": "never-echo"}},
    ):
        with pytest.raises(protocol.ProtocolError, match="invalid control frame") as failure:
            protocol.decode_frame(json.dumps(top | {"report": top["report"] | bad}))
        assert "secret" not in str(failure.value)
    for bad in (
        {"until": now - 5},
        {"until": now + 86400},
        {"request": "bad"},
        {"epoch": "missing"},
        {"extra": True},
    ):
        with pytest.raises(protocol.ProtocolError):
            protocol.decode_frame(json.dumps(top | bad))
    for state in ("unknown", "cancelled", "failed", "expired"):
        extra = {"expires_at": now - 5} if state == "expired" else {}
        item = frame(now, epoch, state=state, result=None, **extra)
        assert protocol.decode_frame(protocol.encode_frame(item)) == item


@pytest.fixture
def registered(tmp_path):
    cfg = tmp_path / "cfg.yaml"
    data = tmp_path / "data"
    cfg.write_text(json.dumps({"data_dir": str(data)}), encoding="utf-8")
    store = Store.open_in(data)
    store.computers.issue("home", tmp_path / "home.key", display_name="Home")
    epoch = uuid4()
    store.computers.connection_opened("home", epoch, ["work"])
    try:
        yield store, epoch, int(time.time()), cfg
    finally:
        store.close()


def test_ack_only_after_commit_and_immutable_across_restart(registered, tmp_path):
    store, epoch, now, _ = registered
    inbox = store.offline_reports
    item = frame(now, epoch)
    path = tmp_path / "data" / DB_FILENAME
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert inbox.receive("home", 1, item, now=now) == "retry"
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        other.execute("ROLLBACK")
        assert not inbox.recent("home")
        store._conn.execute("""CREATE TRIGGER blocked BEFORE INSERT ON offline_reports
                            BEGIN SELECT RAISE(ABORT,'no space'); END""")
        assert inbox.receive("home", 1, item, now=now) == "retry"
        store._conn.execute("DROP TRIGGER blocked")
        assert not inbox.recent("home")
        assert inbox.receive("home", 1, item, now=now) == "stored"
        assert other.execute("SELECT COUNT(*) FROM offline_reports").fetchone() == (1,)
    original = inbox.recent("home", ID, now=now)
    assert len(original) == 1 and original[0]["result"] == SAMPLE
    assert original[0]["received_at"] == now and original[0]["computer"] == "home"
    assert not inbox.recent("home", "c" * 32, now=now)
    store.close()
    with closing(Store.open(path)) as restarted:
        newer = uuid4()
        restarted.computers.connection_opened("home", newer, ["work"])
        inbox = restarted.offline_reports
        with pytest.raises(protocol.ProtocolError):
            inbox.receive("home", 1, item, now=now + 1)
        repeat = frame(now, newer)
        assert inbox.receive("home", 1, repeat, now=now + 2) == "stored"
        assert (
            inbox.receive("home", 1, frame(now, newer, result=SAMPLE | {"passed": 30}), now=now + 3)
            == "conflict"
        )
        assert inbox.recent("home", now=now + 3) == original
        assert restarted._conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert restarted._conn.execute("SELECT COUNT(*) FROM job_recovery").fetchone()[0] == 0


def test_single_computer_scope_current_epoch_rotation_and_purge(registered, tmp_path):
    store, epoch, now, _ = registered
    inbox = store.offline_reports
    item = frame(now, epoch)
    assert inbox.receive("home", 1, item, now=now) == "stored"
    store.computers.issue("mini", tmp_path / "mini.key", display_name="Other")
    newer = uuid4()
    store.computers.connection_opened("mini", newer, ["work"])
    with pytest.raises(protocol.ProtocolError):
        inbox.receive("mini", 1, item, now=now)
    assert not inbox.recent("mini")
    assert (
        inbox.receive("mini", 1, frame(now, newer, result=SAMPLE | {"passed": 3}), now=now)
        == "stored"
    )
    store.computers.connection_closed("home", epoch, "lost_contact")
    with pytest.raises(protocol.ProtocolError):
        inbox.receive("home", 1, item, now=now)
    assert inbox.recent("home")[0]["result"] == SAMPLE
    store.computers.issue("home", tmp_path / "rotated.key")
    with pytest.raises(protocol.ProtocolError):
        inbox.receive("home", 1, item, now=now)
    assert not inbox.recent("home")
    assert inbox.recent("mini")[0]["result"]["passed"] == 3
    store.computers.revoke("mini")
    with pytest.raises(ValueError):
        inbox.recent("mini")
    assert store._conn.execute("SELECT COUNT(*) FROM offline_reports").fetchone()[0] == 0


def test_deadline_clock_and_capacity_do_not_evict_a_current_result(registered, monkeypatch):
    from acp_gateway.storage import offline_reports

    store, epoch, now, _ = registered
    inbox = store.offline_reports
    item = frame(now, epoch)
    assert inbox.receive("home", 1, item, now=item.until) == "expired"
    assert inbox.receive("home", 1, frame(now + 400, epoch), now=now) == "retry"
    assert not inbox.recent("home")
    monkeypatch.setattr(offline_reports, "PER_COMPUTER", 1)
    assert inbox.receive("home", 1, item, now=now) == "stored"
    assert inbox.receive("home", 1, item, now=now + 2) == "stored"
    assert inbox.receive("home", 1, frame(now, epoch, task_id="c" * 32), now=now) == "retry"
    expires = item.report.updated_at + 86400
    assert len(inbox.recent("home", now=expires - 1)) == 1
    assert not inbox.recent("home", now=expires)
    assert inbox.expire(limit=10, now=expires) == 1


def test_administrator_cli_reads_without_secrets_or_metadata(registered, capsys):
    store, epoch, now, cfg = registered
    assert store.offline_reports.receive("home", 1, frame(now, epoch), now=now) == "stored"
    args = ["--config", str(cfg), "computers", "reports", "home"]
    assert main([*args, "--task-id", ID]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out)[0]["result"] == SAMPLE
    assert not any(
        term in out
        for term in ("acpc_", "credential", "generation", str(epoch), "owner", "request")
    )
    assert main([*args, "--task-id", "../bad"]) == 1
    out, err = capsys.readouterr()
    assert not out and "bad" not in err


def test_reports_do_not_upgrade_a_live_database_and_migration_is_reversible_by_backup(
    tmp_path, capsys
):
    data = tmp_path / "old"
    data.mkdir(mode=0o700)
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(json.dumps({"data_dir": str(data)}), encoding="utf-8")
    path = data / DB_FILENAME
    args = ["--config", str(cfg), "computers", "reports", "home"]
    assert main(args) == 1
    assert not path.exists()
    with closing(sqlite3.connect(path, isolation_level=None)) as raw:
        for i, sql in database._migrations():
            if i == 17:
                break
            raw.executescript(sql)
        raw.execute("PRAGMA user_version=16")
        raw.execute("INSERT INTO channel_state VALUES('scope','existing','1')")
        with closing(sqlite3.connect(tmp_path / "backup.db")) as copy:
            raw.backup(copy)
        assert main(args) == 1
        assert raw.execute("PRAGMA user_version").fetchone() == (16,)
    capsys.readouterr()
    with closing(Store.open(path)) as updated:
        assert updated.schema_version == 18
        assert updated.channel_state("scope", "existing") == 1
        assert updated._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
        assert backup.execute("PRAGMA user_version").fetchone() == (16,)
        assert backup.execute(
            "SELECT value FROM channel_state WHERE key='existing'"
        ).fetchone() == ("1",)


async def test_core_startup_prunes_only_old_copies_in_its_batch(registered):
    from acp_gateway.config import RetentionSettings
    from acp_gateway.core import GatewayCore

    store, epoch, now, _ = registered
    inbox = store.offline_reports
    for i, stamp in enumerate([now - 86450, now - 86420, now - 85000]):
        assert (
            inbox.receive("home", 1, frame(stamp, epoch, task_id=str(i) * 32), now=stamp)
            == "stored"
        )

    def count():
        return store._conn.execute("SELECT COUNT(*) FROM offline_reports").fetchone()[0]

    core = GatewayCore(store, {}, retention=RetentionSettings(batch_size=1))
    try:
        assert count() == 3
        await core.start()
        assert count() == 2
        core._sweep_retention()
        assert count() == 1 and inbox.recent("home")[0]["task_id"] == "2" * 32
    finally:
        await core.close()
