"""Exercise the 0.2.8 database boundary with the real WAL backup and migrations."""

import sqlite3
from contextlib import closing, contextmanager

import pytest

from acp_gateway.maintenance_worker import restore, snapshot
from acp_gateway.storage import Conversation, JobStatus, Store, db


@contextmanager
def schema_10(monkeypatch):
    legacy = [(n, sql) for n, sql in db._migrations() if n <= 10]
    with monkeypatch.context() as patch:
        patch.setattr(db, "_migrations", lambda: legacy)
        yield


def test_upgrade_preserves_turns_and_rollback_does_not_repeat_delivery(tmp_path, monkeypatch):
    folder = tmp_path / "Данные проекта"
    prefix, entry, path = folder / "program", folder / "entry", folder / "gateway.db"
    prefix.mkdir(parents=True)
    (prefix / "version").write_text("old")
    entry.write_text("old")
    plan = {"prefix": str(prefix), "entry": str(entry), "database": str(path)}
    backup = tmp_path / "snapshot"
    chat = Conversation("telegram", "123", "test")

    with schema_10(monkeypatch), closing(Store.open(path)) as old:
        assert old.schema_version == 10
        old._conn.execute("PRAGMA wal_autocheckpoint = 0")
        session = old.add_session(chat, "session", "/project")
        for job in ("sent", "sending", "ready"):
            old.add_job(job, session.id, delivery_namespace="tg")
            old.finish_job(job, JobStatus.COMPLETED, answer="Ответ " + job)
        assert old.deliveries.claim("tg", "sent")
        assert old.deliveries.bind_content("tg", "sent", "a" * 64)
        old.deliveries.acknowledge("tg", "sent", last=True)
        assert old.deliveries.claim("tg", "sending")
        assert path.with_name("gateway.db-wal").stat().st_size > 0
        snapshot(plan, backup)

    (prefix / "version").write_text("new")
    entry.write_text("new")
    with closing(Store.open(path)) as current:
        assert current.schema_version >= 12
        assert current.active_session(chat).id == session.id
        assert current.job("sent").answer == "Ответ sent"
        assert current.dialogue_turn(session.id, "sent")["turn"]["prompt"] is None
        assert current.job_context("sent") is None
        sent = current.deliveries.get("tg", "sent")
        assert sent["presentation"] is None and sent["content_hash"] == "a" * 64
        current.deliveries.recover("tg")
        assert current.deliveries.get("tg", "sending")["state"] == "unknown"
        assert current.deliveries.due("tg")["job_id"] == "ready"
        current.add_job("new", session.id, prompt="Вопрос", context={"model": "demo"})

    with closing(Store.open(path)) as reopened:
        assert reopened.dialogue_turn(session.id, "new")["turn"]["prompt"] == "Вопрос"
        assert reopened.job_context("new") == {"model": "demo"}
    with schema_10(monkeypatch), pytest.raises(db.SchemaTooNewError):
        Store.open(path)

    restore(plan, backup)
    assert (prefix / "version").read_text() == entry.read_text() == "old"
    with schema_10(monkeypatch), closing(Store.open(path)) as previous:
        assert previous.schema_version == 10
        assert previous.job("new") is None
        assert previous.job("sent").answer == "Ответ sent"
        assert previous.deliveries.get("tg", "sent")["state"] == "delivered"
        for job in ("sending", "ready"):
            assert previous.deliveries.get("tg", job)["state"] == "unknown"
        assert previous.deliveries.due("tg") is None
        assert previous._conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_failure_in_schema_12_also_rolls_back_schema_11(tmp_path, monkeypatch):
    path = tmp_path / "gateway.db"
    with schema_10(monkeypatch), closing(Store.open(path)) as old:
        old._conn.execute("CREATE TABLE job_context (conflict TEXT)")
    with pytest.raises(sqlite3.OperationalError, match="job_context already exists"):
        Store.open(path)

    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (10,)
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('job_prompts', 'jobs_dialogue_history')"
        ).fetchall()
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        connection.execute("DROP TABLE job_context")
    with closing(Store.open(path)) as retried:
        assert retried.schema_version >= 12
