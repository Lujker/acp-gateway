"""A short concurrent permission read must not cancel a local group update."""

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest

from acp_gateway.connectors import mesh_group_store as groups
from acp_gateway.connectors import mesh_membership as membership
from acp_gateway.connectors import offline_storage as storage
from unit.test_mesh_membership import full
from unit.test_mesh_membership import lab as lab


@contextmanager
def _reader(data):
    path = data / "groups" / "membership.db"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as reader:
        reader.execute("BEGIN")
        before = reader.execute("SELECT head FROM policy").fetchone()
        yield reader
        assert reader.execute("SELECT head FROM policy").fetchone() == before


@pytest.mark.parametrize("expire", [False, True])
def test_short_read_during_commit_rechecks_time_after_wait(lab, monkeypatch, expire):
    full(lab)
    data = lab.desk.settings.resolved_data_dir()
    reading = threading.Event()
    commit = threading.Event()
    original = storage._Journal.commit

    def trace(self):
        commit.set()
        return original(self)

    def brief_lock():
        with _reader(data):
            reading.set()
            assert commit.wait(10)
            # This reader holds an old snapshot while SQLite needs its
            # exclusive commit lock. It never writes either journal file.
            time.sleep(0.015)
            if expire:
                lab.clock[0] += 1800

    lab.clock[1] += 1
    monkeypatch.setattr(storage._Journal, "commit", trace)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(brief_lock)
        assert reading.wait(10)
        try:
            state = membership.status(lab.desk, "home")
        finally:
            commit.set()
            task.result(timeout=10)
    assert state["state"] == ("expired" if expire else "active")
    assert membership.status(lab.desk, "home")["state"] == state["state"]


def test_long_read_and_other_writer_still_fail_closed(tmp_path):
    with groups.open_groups(tmp_path, create=True) as ledger:
        timeout = ledger.db.execute("PRAGMA busy_timeout").fetchone()[0]
        assert 0 < timeout <= 150
        with pytest.raises(storage.JournalBusy), groups.open_groups(tmp_path):
            pytest.fail("the writer lease must stay nonblocking")
    with _reader(tmp_path) as reader:
        before = reader.execute("SELECT head FROM policy").fetchone()
        with pytest.raises(ValueError, match="storage unavailable"), groups.open_groups(tmp_path):
            pytest.fail("busy commit must not grant access")
        assert reader.execute("SELECT head FROM policy").fetchone() == before
    with groups.open_groups(tmp_path) as current:
        assert current.reliable
    with storage.journal(tmp_path, create=True) as (tasks, _):
        assert tasks.execute("PRAGMA busy_timeout").fetchone()[0] == 0
