"""An explicitly selected, settled observation is a different kind of receipt."""

import json
import sqlite3
import time
from contextlib import closing
from uuid import uuid4

import pytest

from acp_gateway.cli.main import main
from acp_gateway.connectors import protocol as p
from acp_gateway.connectors.relay import RelayPeer
from acp_gateway.storage import DB_FILENAME, Store
from acp_gateway.storage import db as database
from unit.test_offline_reports import frame as counts
from unit.test_offline_reports import registered as registered

JOB = "b" * 32


def summary(now, endpoint="reachable", **extra):
    return (
        dict(
            action="agent-check",
            task_id=JOB,
            state="succeeded" if endpoint == "reachable" else "failed",
            created_at=now - 20,
            updated_at=now - 5,
            expires_at=now + 100,
            result={"endpoint": endpoint, "model": "unverified"},
        )
        | extra
    )


def envelope(epoch, now, **changes):
    return p.OfflineAgentReport(
        epoch=epoch, request=uuid4(), until=now + 120, report=summary(now, **changes)
    )


def test_closed_check_format_has_no_profile_or_model_claim():
    epoch, now = uuid4(), 1_798_000_000
    item = envelope(epoch, now)
    data = json.loads(p.encode_frame(item))
    assert data["type"] == "offline_agent_report"
    for endpoint in ("reachable", "unavailable", "incompatible", "auth-required"):
        row = envelope(epoch, now, endpoint=endpoint)
        assert p.decode_frame(p.encode_frame(row)) == row
    for final in ("expired", "cancelled"):
        row = envelope(epoch, now, state=final, result=None, expires_at=now - 5)
        assert p.decode_frame(p.encode_frame(row)) == row
    for changes in (
        {"agent": "private"},
        {"url": "private"},
        {"computer": "other"},
        {"action": "test-report"},
        {"updated_at": True},
        {"created_at": now + 1},
        {"expires_at": now + 901},
        {"task_id": "x" * 32},
        {"result": None},
        {"state": "failed"},
        {"state": "unknown", "result": None},
        {"state": "cancelled"},
        {"state": "prepared", "result": None},
        {"state": "expired", "result": None},
        {"result": {"endpoint": "reachable", "model": "available"}},
        {"result": {"endpoint": "reachable", "model": "unverified", "text": "private"}},
        {"result": {"endpoint": "unknown", "model": "unverified"}, "state": "failed"},
    ):
        with pytest.raises(p.ProtocolError, match="invalid control frame") as failure:
            p.decode_frame(json.dumps(data | {"report": data["report"] | changes}))
        assert "private" not in str(failure.value)
    for changes in (
        {"type": "offline_report"},
        {"until": now - 5},
        {"until": now + 86400},
        {"alias": "private"},
    ):
        with pytest.raises(p.ProtocolError):
            p.decode_frame(json.dumps(data | changes))
    welcome = dict(type="welcome", connection_id=str(epoch))
    for value in (True, False, 1.0, 2, "1"):
        with pytest.raises(p.ProtocolError):
            p.decode_frame(json.dumps(welcome | {"offline_agent_results": value}))


def test_agent_history_separated_and_immutable_on_restart(registered, tmp_path, capsys):
    store, epoch, now, cfg = registered
    inbox = store.offline_reports
    frame = envelope(epoch, now)
    path = tmp_path / "data" / DB_FILENAME
    with closing(sqlite3.connect(path, isolation_level=None)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        assert inbox.receive("home", 1, frame, now=now) == "retry"
        lock.execute("ROLLBACK")
        assert inbox.receive("home", 1, frame, now=now) == "stored"
        assert lock.execute("SELECT kind FROM offline_reports").fetchone() == ("agent-check",)
    assert inbox.receive("home", 1, counts(now, epoch), now=now) == "conflict"
    assert (
        inbox.receive("home", 1, envelope(epoch, now, endpoint="unavailable"), now=now)
        == "conflict"
    )
    assert inbox.receive("home", 1, envelope(epoch, now), now=now) == "stored"
    assert inbox.receive("home", 1, counts(now, epoch, task_id="c" * 32), now=now) == "stored"
    assert [r["task_id"] for r in inbox.recent("home")] == ["c" * 32]
    args = ["--config", str(cfg), "computers", "agent-checks", "home", "--task-id", JOB]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == [
        dict(computer="home", received_at=now, **summary(now))
    ]
    assert inbox.recent("home", "c" * 32, agent=True) == []
    with closing(Store.open(path)) as reopened:
        assert len(reopened.offline_reports.recent("home", agent=True)) == 1
        assert not reopened.offline_reports.recent("home", agent=True, now=now + 86400)
        reopened.computers.revoke("home")
        assert reopened._conn.execute("SELECT count(*) FROM offline_reports").fetchone()[0] == 0
    with pytest.raises(p.ProtocolError):
        inbox.receive("home", 1, frame, now=now)


def test_opening_v17_is_explicit_and_preserves_a_report_and_backup(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    path = data / DB_FILENAME
    cfg = tmp_path / "config.yaml"
    cfg.write_text(json.dumps({"data_dir": str(data)}), encoding="utf-8")
    now = int(time.time())
    with closing(sqlite3.connect(path, isolation_level=None)) as before:
        for version, sql in database._migrations():
            if version > 17:
                break
            before.executescript(sql)
        before.execute("PRAGMA user_version=17")
        before.row_factory = sqlite3.Row
        old = Store(before)
        old.computers.issue("home", tmp_path / "key", display_name="Home")
        entry = counts(now, uuid4()).report.model_dump_json()
        before.execute(
            "INSERT INTO offline_reports VALUES(?,?,?,?,?,?)",
            ("home", 1, JOB, entry, now, now + 300),
        )
        with closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
            before.backup(backup)
        assert main(["--config", str(cfg), "computers", "agent-checks", "home"]) == 1
        assert before.execute("PRAGMA user_version").fetchone()[0] == 17
    with closing(Store.open(path)) as updated:
        assert updated.schema_version == 18
        assert updated.offline_reports.recent("home", JOB)[0]["action"] == "test-report"
        assert not updated.offline_reports.recent("home", agent=True)
        assert not updated._conn.execute("PRAGMA foreign_key_check").fetchall()
    with closing(sqlite3.connect(tmp_path / "backup.db")) as backup:
        assert backup.execute("PRAGMA user_version").fetchone() == (17,)
        assert backup.execute("SELECT outcome FROM offline_reports").fetchone() == (entry,)


async def test_separate_epoch_and_direction_for_agent_receipts():
    epoch = uuid4()
    msg = envelope(epoch, 1_798_000_000)
    sent = []
    recorded = []

    async def stream(frame):
        yield p.encode_frame(frame)

    async def send(frame):
        sent.append(frame)

    def accept(frame):
        recorded.append(frame)
        return "stored"

    for obj, opts in (
        (msg, dict(on_offline_report=accept)),
        (msg, dict(on_offline_agent_report=accept, relay_only=True)),
        (msg.model_copy(update={"epoch": uuid4()}), dict(on_offline_agent_report=accept)),
        (counts(1_798_000_000, epoch), dict(on_offline_agent_report=accept)),
    ):
        relay = RelayPeer(stream(obj), epoch, ["work"], **opts)
        with pytest.raises(p.ProtocolError):
            await relay._read()
    assert not recorded
    relay = RelayPeer(stream(msg), epoch, ["work"], on_offline_agent_report=accept)
    relay.send = send
    await relay._read()
    assert recorded == [msg] and len(sent) == 1
    assert isinstance(sent[0], p.OfflineAgentAck) and sent[0].task_id == JOB
    assert p.decode_frame(p.encode_frame(sent[0])) == sent[0]


def test_explain_receipt_distinguishes_the_copy_from_an_ack_or_live_path(
    registered, monkeypatch, capsys
):
    import socket

    store, epoch, now, cfg = registered
    args = ["--config", str(cfg), "computers", "agent-checks", "home", "--explain"]
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("connection"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("DNS"))
    assert main(args) == 1
    assert "--task-id" in capsys.readouterr().err
    args.extend(["--task-id", JOB])

    def state():
        assert main([*args, "--json"]) == 0
        return json.loads(capsys.readouterr().out)["observations"][0]

    assert state()["delivery"] == "unknown"
    item = envelope(epoch, now, endpoint="auth-required")
    assert store.offline_reports.receive("home", 1, item, now=now) == "stored"
    store.computers.connection_closed("home", epoch, "lost_contact")
    copy = state()
    assert copy["execution"] == "failed" and copy["endpoint"] == "auth-required"
    assert copy["delivery"] == "stored" and copy["device"]["status"] == "unknown"
    assert copy["execution_age_s"] - copy["receipt_age_s"] == 5
    assert copy["model_availability"] == "unverified"
    assert main([*args, "--lang", "en"]) == 0
    text = capsys.readouterr().out
    assert "Receipt" in text and "authentication" in text and "unverified" in text
    assert main([*args, "--json", "--lang", "ru"]) == 0
    capsys.readouterr()
    args[3] = "reports"
    assert state()["delivery"] == "unknown"
    args[3] = "agent-checks"
    store.computers.issue("home", cfg.parent / "rotated.key")
    assert state()["delivery"] == "unknown"
    store.computers.revoke("home")
    assert main([*args, "--json"]) == 1
    assert not capsys.readouterr().out


@pytest.mark.parametrize("agent", [True, False])
def test_review_receipt_clock_skew_never_puts_work_after_arrival(registered, agent):
    from datetime import UTC, datetime

    from acp_gateway import diagnostics

    store, epoch, now, _ = registered
    frame = (
        envelope(epoch, now, updated_at=now + 30)
        if agent
        else counts(now, epoch, updated_at=now + 30)
    )
    assert store.offline_reports.receive("home", 1, frame, now=now) == "stored"
    (row,) = store.offline_reports.recent("home", agent=agent, now=now)
    obs = diagnostics.offline(row, datetime.fromtimestamp(now + 40, UTC), receipt=True)
    assert obs["receipt_age_s"] == 40
    assert obs["execution_age_s"] is None
    assert obs["execution"] == "succeeded" and obs["delivery"] == "stored"
