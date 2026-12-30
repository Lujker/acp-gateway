"""One foreground permission, distinct from mesh membership and dispatcher login."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import offline
from fakes.offline import SAMPLE, TOKEN, enrolled, report

PIN = "AB:" * 31 + "AB"


@pytest.fixture
def local(tmp_path, monkeypatch):
    from acp_gateway.connectors import offline_grant as auth

    cfg = enrolled(tmp_path)
    clock = SimpleNamespace(utc=1_798_000_000, elapsed=100.25)
    monkeypatch.setattr(offline, "now", lambda: clock.utc)
    monkeypatch.setattr("acp_gateway.connectors.offline_clock._elapsed_ns", lambda: 10**12)
    monkeypatch.setattr(auth, "monotonic", lambda: clock.elapsed)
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

    def command(cmd, task=None, **kw):
        return offline.execute(cfg, cmd, task_id=task, **kw)

    command("enable")
    job = command("prepare", ttl=15)["task_id"]

    def issue(task=job, fingerprint=PIN, **options):
        return auth.Grant.issue(cfg, contact, task, fingerprint=fingerprint, **options)

    def ask(grant, op, task=job, peer="mini", *, window=8):
        return grant.perform(peer, op, task, until=clock.elapsed + window)

    return SimpleNamespace(
        issue=issue,
        ask=ask,
        contact=contact,
        online=online,
        clock=clock,
        command=command,
        cfg=cfg,
        job=job,
    )


def test_one_confirmed_owner_one_job_no_other_surface(local):
    s = local
    for bad in (None, "", "wrong", PIN[:-2] + "CD"):
        with pytest.raises(ValueError):
            s.issue(fingerprint=bad)
    for bad in (True, 0, -1, 601, 600.0, "10"):
        with pytest.raises(ValueError):
            s.issue(ttl=bad)
    for name in ("allow_run", "allow_cancel"):
        with pytest.raises(ValueError):
            s.issue(**{name: 1})
    with pytest.raises(ValueError):
        s.issue(task="0" * 32)
    grant = s.issue(fingerprint=PIN.lower())
    assert grant.expires == s.clock.utc + 180
    assert grant.permissions == {"show"}
    assert TOKEN not in repr(grant) and repr(s.contact.owner) not in repr(grant)
    other = s.command("prepare")["task_id"]
    expected = s.command("show", s.job)
    for operation in (
        "run",
        "cancel",
        "queue",
        "prepare",
        "list",
        "disable",
        "status",
        "exec",
        "prompt",
    ):
        with pytest.raises(ValueError):
            s.ask(grant, operation)
    for change in ({"task": other}, {"peer": "other"}, {"task": "../x"}, {"window": 0}):
        with pytest.raises(ValueError):
            s.ask(grant, "show", **change)
    assert s.ask(grant, "show") == expected
    assert s.command("show", other)["state"] == "prepared"


def test_replacement_same_second_and_quick_disable_cannot_revive_old_session(local):
    s = local
    first = s.issue(allow_run=True)
    again = s.issue()
    assert first.expires == again.expires
    with pytest.raises(ValueError):
        s.ask(first, "run")
    assert s.ask(again, "show")["state"] == "prepared"
    s.command("disable")
    s.command("enable")
    with pytest.raises(ValueError):
        s.ask(again, "show")
    current = s.issue()
    assert s.ask(current, "show")["state"] == "cancelled"
    current.close()
    with pytest.raises(ValueError):
        s.ask(current, "show")


def test_abort_before_command_and_late_duplicate_use_original_record(local, tmp_path):
    s = local
    cancel = s.issue(allow_cancel=True)
    with pytest.raises(ValueError):
        s.ask(cancel, "run")
    assert s.ask(cancel, "cancel")["state"] == "cancelled"
    with pytest.raises(ValueError):
        s.issue(allow_run=True)
    job = s.command("prepare", ttl=15)["task_id"]
    both = s.issue(task=job, allow_cancel=True, allow_run=True)
    stop = s.ask(both, "cancel", job)
    assert s.ask(both, "run", job) == stop
    assert stop["state"] == "cancelled"
    job = s.command("prepare", ttl=15)["task_id"]
    launch = s.issue(task=job, allow_run=True)
    with pytest.raises(ValueError):
        s.ask(launch, "cancel", job)
    path = report(tmp_path)
    outcome = s.ask(launch, "run", job)
    assert outcome["result"] == SAMPLE
    path.unlink()
    s.clock.elapsed += 16
    s.clock.utc += 16
    assert s.ask(launch, "run", job) == s.ask(launch, "show", job) == outcome
    assert s.command("run", job) == outcome


def test_permission_may_outlive_task_but_not_its_owner_grant(local, tmp_path):
    s = local
    s.command("disable")
    s.command("enable", ttl=30)
    job = s.command("prepare", ttl=10)["task_id"]
    grant = s.issue(task=job, allow_run=True, ttl=600)
    assert grant.expires == s.clock.utc + 30
    report(tmp_path)
    s.clock.elapsed += 10
    s.clock.utc += 10
    assert s.ask(grant, "run", job)["state"] == "expired"
    s.clock.elapsed += 20
    s.clock.utc += 20
    assert not grant.live()
    with pytest.raises(ValueError):
        s.ask(grant, "show", job)
    with pytest.raises(ValueError):
        s.issue(task=job)
    s.command("enable")
    assert s.ask(s.issue(task=job), "show", job)["state"] == "expired"


@pytest.mark.parametrize(("wall", "mono"), [(-1, 0), (0, -1), (10, 10), (0, 10), (6, 0), (0, 5)])
def test_bad_clocks_or_timeout_stop_permission_permanently(local, wall, mono):
    g = local.issue(ttl=10)
    local.clock.elapsed += mono
    local.clock.utc += wall
    assert not g.live()
    local.clock.elapsed -= mono
    local.clock.utc -= wall
    assert not g.live()
    with pytest.raises(ValueError):
        local.ask(g, "show")


def test_revoking_the_pair_or_the_saved_connection_protects_results(local, tmp_path):
    s = local
    g = s.issue()
    s.online[0] = False
    assert not g.live()
    s.online[0] = True
    assert not g.live()
    g = s.issue()
    (tmp_path / "computer.key").write_text("acpc_" + "A" * 43, encoding="ascii")
    with pytest.raises(ValueError):
        s.ask(g, "show")
    with pytest.raises(ValueError):
        s.issue()


@pytest.mark.parametrize("event", ["stopped", "deadline", "pair"])
def test_verify_again_after_admission_before_accessing_report(local, monkeypatch, event):
    from acp_gateway.connectors import offline_storage

    s = local
    grant = s.issue(allow_run=True)
    original = offline_storage._Journal.commit

    def intercept(db):
        original(db)
        row = db.execute("SELECT state FROM tasks WHERE id=?", (s.job,)).fetchone()
        if row and row[0] == "unknown":
            if event == "stopped":
                grant.close()
            elif event == "deadline":
                s.clock.elapsed += 8
                s.clock.utc += 8
            else:
                s.online[0] = False

    monkeypatch.setattr(offline_storage._Journal, "commit", intercept)
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("revoked task ran"))
    with pytest.raises(ValueError):
        s.ask(grant, "run")
    assert s.command("run", s.job)["state"] == "unknown"


def test_even_a_small_observed_clock_reversal_is_final(local):
    grant = local.issue()
    local.clock.elapsed += 4
    local.clock.utc += 4
    assert grant.live()
    local.clock.utc -= 1
    assert not grant.live()
    local.clock.utc += 1
    assert not grant.live()


def test_idle_observation_retries_a_busy_journal_but_does_not_authorize(local):
    from acp_gateway.connectors.offline_storage import journal

    s = local
    grant = s.issue(allow_run=True)
    s.command("prepare")
    with journal(s.cfg.settings.resolved_data_dir()):
        grant.refresh()
        assert grant.live()
        with pytest.raises(ValueError):
            s.ask(grant, "run")
    grant.refresh()
    assert s.ask(grant, "show")["state"] == "prepared"
    s.command("disable")
    grant.refresh()
    assert not grant.live()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop process count")
def test_remote_show_has_one_child_and_three_current_checks(local, monkeypatch):
    from acp_gateway import windows_acl as acl

    grant = local.issue()
    calls = []
    children = []
    launch = acl.subprocess.Popen
    check = acl.check_private_paths

    def start(args, **kw):
        child = launch(args, **kw)
        children.append(child)
        return child

    def record(files, *, directories, purpose):
        calls.append((purpose, tuple(p.name for p in files)))
        return check(files, directories=directories, purpose=purpose)

    monkeypatch.setattr(acl.subprocess, "Popen", start)
    monkeypatch.setattr(acl, "check_private_paths", record)
    for count in (1, 2):
        assert local.ask(grant, "show")["state"] == "prepared"
        assert [purpose for purpose, _ in calls] == [
            "Offline tasks",
            "Offline tasks",
            "Computer credential",
        ]
        assert calls[0][1][-1].endswith(".lock")
        assert any(p.endswith(".db") for p in calls[1][1])
        assert calls[2][1] == ("computer.key",)
        calls.clear()
        assert len(children) == count
        assert children[-1].returncode == 0
