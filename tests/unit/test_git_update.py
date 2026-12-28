"""Offline release updates in disposable local repositories, never the active checkout."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_saved_connector_launch import saved as saved

from acp_gateway import installation, update_runner, updates
from acp_gateway import remote_update_worker as worker
from acp_gateway.cli.main import main
from acp_gateway.connectors.protocol import InstallationReport
from acp_gateway.update_journal import Journal
from acp_gateway.update_service import LocalUpdates


def editable():
    return InstallationReport(
        manager="unmanaged", source="editable", installed_version="0.2.8", platform="win32"
    )


def intent():
    return {
        "id": uuid4().hex,
        "role": "connector",
        "target": "home",
        "version": "0.2.9",
        "current_version": "0.2.8",
        "expires": time.time() + 300,
    }


def config(directory):
    settings = SimpleNamespace(updates=SimpleNamespace(enabled=True, spool_dir=directory))
    return SimpleNamespace(
        settings=settings, config_path=directory / "config", env_file=directory / "env"
    )


def test_git_capability_needs_a_matching_active_local_worker(tmp_path, monkeypatch):
    from acp_gateway import update_service

    local = LocalUpdates(config(tmp_path), role="connector", target="home")
    monkeypatch.setattr(update_service, "installation_report", lambda **kw: editable())
    assert not local.report().can_update
    journal = Journal(local.path)
    pulse = {
        "target": "home",
        "role": "connector",
        "backend": "git",
        "published": time.time(),
        "scope": local.git_scope(),
    }
    try:
        for wrong in [
            {"backend": "uv"},
            {"target": "other"},
            {"scope": "another-checkout"},
            {"role": "dispatcher"},
            {"published": time.time() - 11},
        ]:
            journal.set_worker(pulse | wrong)
            assert not local.report().can_update
        journal.set_worker(pulse)
        assert local.report().can_update
        assert local.version_allowed("0.2.9")
        assert (
            not LocalUpdates(config(tmp_path), role="dispatcher", target="home").report().can_update
        )
        local.config.settings.updates.enabled = False
        assert not local.report().can_update
    finally:
        journal.close()


async def test_git_release_gate_is_never_cached_for_an_unapproved_checkout():
    inventory = updates.UpdateInventory(package_lookup=lambda v: True)
    inventory.latest = "0.2.9"
    approved = editable().model_copy(update={"can_update": True})
    assert await inventory.available_version(editable()) == (None, "unsupported")
    assert await inventory.available_version(approved) == ("0.2.9", "published")
    assert await inventory.available_version(editable()) == (None, "unsupported")


def test_git_policy_requires_explicit_connector_checkout(saved, tmp_path, monkeypatch):
    cfg, _ = saved
    env = tmp_path / "private.env"
    env.write_text("")
    policy = tmp_path / "policy.json"
    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {"manager": "unmanaged", "source": "editable", "version": "0.2.8"},
    )
    with pytest.raises(ValueError, match="registry"):
        update_runner.init_policy(policy, cfg, env, role="connector")
    with pytest.raises(ValueError, match="connector"):
        update_runner.init_policy(policy, cfg, env, role="dispatcher", git_checkout=tmp_path)
    assert not policy.exists()
    assert (
        main(
            [
                "--config",
                str(cfg),
                "--env-file",
                str(env),
                "updater",
                "--policy",
                str(policy),
                "--init",
                "--git-checkout",
                str(tmp_path),
            ]
        )
        == 1
    )
    assert not policy.exists()


def git(path, *args):
    return subprocess.run(
        [shutil.which("git"), "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    ).stdout.strip()


def release(path, version, *, requires="3.12"):
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "acp-gateway"\nversion = "{version}"\n'
        f'requires-python = ">={requires}"\n'
    )
    git(path, "add", ".")
    git(
        path,
        "-c",
        "user.name=Tests",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "release " + version,
    )
    git(path, "tag", "v" + version)
    return git(path, "rev-parse", "HEAD")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    from acp_gateway import git_update as gu

    source = tmp_path / "release repository"
    target = tmp_path / "local checkout"
    source.mkdir()
    git(source, "init", "-b", "main")
    release(source, "0.2.8")
    git(tmp_path, "clone", str(source), str(target))
    remote = git(target, "remote", "get-url", "origin")
    monkeypatch.setattr(gu, "ORIGINS", {remote})
    policy = {
        "backend": "git",
        "git": shutil.which("git"),
        "checkout": str(target),
        "origin": remote,
        "role": "connector",
        "target": "home",
        "python": sys.executable,
        "uv": shutil.which("uv"),
    }
    return gu, source, target, policy


def test_pull_exact_release_even_when_main_moves_ahead(checkout):
    gu, source, target, policy = checkout
    expected = release(source, "0.2.9")
    release(source, "0.2.10")
    prepared = gu.prepare_release(policy, intent())
    assert git(target, "rev-parse", "HEAD") == git(source, "rev-parse", "v0.2.8")
    gu.pull_release(policy, prepared)
    assert git(target, "rev-parse", "HEAD") == expected
    assert git(target, "branch", "--show-current") == "main"
    assert git(target, "status", "--porcelain") == ""


@pytest.mark.parametrize("change", ["dirty", "untracked", "branch", "origin", "detached", "head"])
def test_checkout_changed_while_waiting_for_service_stop(checkout, change):
    gu, source, target, policy = checkout
    release(source, "0.2.9")
    prepared = gu.prepare_release(policy, intent())
    if change == "dirty":
        (target / "pyproject.toml").write_text("keep local modifications")
    elif change == "untracked":
        (target / "work.txt").write_text("keep it")
    elif change == "branch":
        git(target, "switch", "-c", "feature")
    elif change == "origin":
        git(target, "remote", "set-url", "origin", str(target.parent))
    elif change == "detached":
        git(target, "switch", "--detach")
    else:
        release(target, "0.2.11")
    before = git(target, "rev-parse", "HEAD"), git(target, "status", "--porcelain")
    with pytest.raises(ValueError):
        gu.pull_release(policy, prepared)
    assert before == (git(target, "rev-parse", "HEAD"), git(target, "status", "--porcelain"))


@pytest.mark.parametrize("fault", ["wrong_version", "dependencies", "diverged", "missing_tag"])
def test_non_release_or_incompatible_source_is_rejected_before_stop(checkout, fault):
    gu, source, target, policy = checkout
    if fault == "wrong_version":
        release(source, "0.2.10")
        git(source, "tag", "v0.2.9")
    elif fault == "dependencies":
        release(source, "0.2.9", requires="3.14")
    elif fault == "diverged":
        release(source, "0.2.9")
        (target / "local.txt").write_text("my commit")
        git(target, "add", "local.txt")
        git(
            target,
            "-c",
            "user.name=Tests",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "diverged",
        )
    before = git(target, "rev-parse", "HEAD")
    with pytest.raises(ValueError):
        gu.prepare_release(policy, intent())
    assert git(target, "rev-parse", "HEAD") == before


def test_ignored_local_files_are_not_replaced(checkout):
    gu, source, target, policy = checkout
    (target / ".git/info/exclude").write_text("private.env\n")
    local = target / "private.env"
    local.write_text("owner-only")
    (source / "private.env").write_text("release")
    release(source, "0.2.9")
    with pytest.raises(ValueError, match="conflicts"):
        gu.prepare_release(policy, intent())
    assert local.read_text() == "owner-only"


def test_changed_remote_never_becomes_an_approved_origin(checkout, monkeypatch):
    gu, _, target, policy = checkout
    monkeypatch.setattr(gu, "ORIGINS", {"https://github.com/Lujker/acp-gateway.git"})
    with pytest.raises(ValueError, match="approved"):
        gu.inspect_checkout(policy)
    assert git(target, "status", "--porcelain") == ""


def test_private_policy_selects_only_its_own_venv(saved, tmp_path, monkeypatch):
    from acp_gateway import git_update as gu

    cfg, _ = saved
    env = tmp_path / "private.env"
    env.write_text("")
    policy = tmp_path / "private" / "updater.json"
    commands = tmp_path / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
    fields = {
        "backend": "git",
        "checkout": str(tmp_path),
        "git": str(tmp_path / "git"),
        "origin": "https://github.com/Lujker/acp-gateway.git",
        "python": str(commands / ("python.exe" if sys.platform == "win32" else "python")),
        "entry": str(commands / ("acpgw.exe" if sys.platform == "win32" else "acpgw")),
        "uv": str(tmp_path / "uv"),
    }
    monkeypatch.setattr(gu, "policy_fields", lambda root: fields)
    monkeypatch.setattr(
        installation, "installation_info", lambda: {"manager": "unmanaged", "source": "editable"}
    )
    update_runner.init_policy(policy, cfg, env, role="connector", git_checkout=tmp_path)
    assert "acpc_" not in policy.read_text()
    assert worker.load_policy(policy)["scope"] == worker.git_scope(tmp_path, cfg, env)
    with pytest.raises(FileExistsError):
        update_runner.init_policy(policy, cfg, env, role="connector", git_checkout=tmp_path)
    raw = json.loads(policy.read_text())
    for bad in [{"entry": str(tmp_path / "other")}, {"role": "dispatcher"}, {"git": "git"}]:
        policy.write_text(json.dumps(raw | bad))
        with pytest.raises(ValueError):
            worker.load_policy(policy)


def test_git_operation_cannot_cross_backend_or_checkout(tmp_path):
    from acp_gateway.connectors.protocol import UpdateRequest

    local = LocalUpdates(config(tmp_path), role="connector", target="home", idle_check=lambda: True)
    policy = {"backend": "git", "scope": local.git_scope(), "role": "connector", "target": "home"}
    journal = Journal(local.path)
    try:
        journal.set_worker({**policy, "published": time.time()})
        request = UpdateRequest(
            request=uuid4(),
            epoch=uuid4(),
            operation=uuid4(),
            action="execute",
            actor="owner",
            current_version="0.2.8",
            target_version="0.2.9",
            expires=time.time() + 180,
        )
        assert local.request(request).status == "queued"
        row = journal.get(request.operation)
        assert worker.valid_intent(policy, row)
        assert not worker.valid_intent(policy | {"scope": "other"}, row)
        assert not worker.valid_intent(policy | {"backend": "uv"}, row)
        assert not worker.valid_intent(policy, row | {"binding": "old-epoch"})
    finally:
        journal.close()


@pytest.mark.parametrize("reason", ["busy", "activity_unknown", "maintenance_reserved", ""])
def test_worker_uses_live_preflight_and_sends_only_local_policy_and_id(reason, monkeypatch):
    row = intent() | {"binding": "git:local:epoch"}
    policy = {
        "backend": "git",
        "role": "connector",
        "target": "home",
        "scope": "local",
        "policy_file": "/private/policy.json",
        "python": "/local/python",
    }
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        worker,
        "version_info",
        lambda p: {
            "manager": "unmanaged",
            "source": "editable",
            "version": "0.2.9" if calls else "0.2.8",
        },
    )
    monkeypatch.setattr(worker, "load_policy", lambda *args: policy)
    monkeypatch.setattr(worker, "connector_preflight", lambda p: reason)
    monkeypatch.setattr(worker.subprocess, "run", run)
    outcome = worker.execute(policy, row)
    if reason:
        assert outcome == ("failed", reason)
        assert not calls
    else:
        assert outcome == ("succeeded", "")
        assert calls == [
            [
                "/local/python",
                "-I",
                "-m",
                "acp_gateway.git_update",
                "/private/policy.json",
                row["id"],
            ]
        ]


@pytest.mark.parametrize(
    "mode",
    [
        "success",
        "busy",
        "build",
        "stop_failed",
        "install_failed",
        "restore_log",
        "final_log",
        "preview_source",
    ],
)
def test_controlled_service_cycle_never_replays_a_git_update(checkout, tmp_path, monkeypatch, mode):
    from contextlib import nullcontext

    gu, source, target, policy = checkout
    expected = release(source, "0.2.9")
    old = git(target, "rev-parse", "HEAD")
    policy.update(
        scope="local", spool_dir=str(tmp_path), entry="acpgw", config="cfg", env_file="env"
    )
    row = intent() | {"binding": "git:local:epoch", "status": "running"}
    unit = tmp_path / "connector.service"
    unit.write_text("mock unit")
    service = {
        "role": "connector",
        "running": True,
        "enabled": True,
        "pid": "1",
        "unit": str(unit),
        "definition": "mock unit",
        "config": "cfg",
        "env_file": "env",
    }
    state = {"ActiveState": "active", "MainPID": "1"}
    calls = []

    def control(service, action):
        calls.append(action)
        if action == "stop" and mode == "stop_failed":
            raise ValueError("did not stop")
        if action == "stop":
            state.update(ActiveState="inactive", MainPID="0")
        elif action == "start":
            state.update(ActiveState="active", MainPID="2")

    def admission(plan, service, action):
        calls.append(action)
        if mode == "busy":
            raise ValueError("not idle")
        if action == "prepare":
            Path(plan["reservation"]).write_text("held")

    def metadata(policy, *, preview=None):
        calls.append("preview" if preview else "install")
        if preview and mode == "preview_source":
            candidate = Path(policy["checkout"])
            assert (
                candidate != target
                and (candidate / "pyproject.toml").read_bytes()
                == (source / "pyproject.toml").read_bytes()
            )
            assert state["ActiveState"] == "active"
        if (preview and mode == "build") or (not preview and mode == "install_failed"):
            raise ValueError("no metadata")
        if not preview:
            assert state["ActiveState"] == "inactive"

    monkeypatch.setattr(gu, "install_metadata", metadata)
    monkeypatch.setattr(gu, "validate_selection", lambda p: None)
    monkeypatch.setattr(
        gu,
        "version_info",
        lambda p: {"manager": "unmanaged", "source": "editable", "version": "0.2.9"},
    )
    monkeypatch.setattr(installation, "_service_update_guard", lambda args: nullcontext())
    monkeypatch.setattr(installation, "runtime_lease", lambda **kw: nullcontext())
    monkeypatch.setattr(gu.service_update, "inspect_service", lambda *args: service)
    monkeypatch.setattr(gu.service_update, "preflight_activity", lambda service: None)
    sw = gu.service_update_worker
    monkeypatch.setattr(sw, "admission", admission)
    monkeypatch.setattr(sw, "control", control)
    monkeypatch.setattr(sw, "state", lambda service: state.copy())
    monkeypatch.setattr(
        sw, "cli", lambda *a, **kw: json.dumps({"state": "running", "reserved": False})
    )
    record = sw.record

    def fail_record(plan, status, phase, *args, **kwargs):
        if (mode == "restore_log" and phase == "restore-services") or (
            mode == "final_log" and phase == "complete"
        ):
            raise OSError("disk full")
        return record(plan, status, phase, *args, **kwargs)

    monkeypatch.setattr(sw, "record", fail_record)
    result = gu.apply(policy, row)
    if mode == "build":
        assert result == 10 and calls == ["preview"]
    elif mode == "busy":
        assert result != 0 and calls == ["preview", "prepare"]
    elif mode == "stop_failed":
        assert result != 0 and "resume" in calls and "install" not in calls
    else:
        assert (result == 0) == (mode in {"success", "preview_source"})
        if mode in {"restore_log", "final_log"}:
            assert result == 1
        assert calls == ["preview", "prepare", "disable", "stop", "install", "enable", "start"]
        assert gu.apply(policy, row) != 0
        assert calls.count("install") == 1
    assert state["ActiveState"] == "active"
    assert git(target, "rev-parse", "HEAD") == (expected if "install" in calls else old)


def test_editable_start_observes_an_opted_in_worker_without_provisioning(tmp_path, monkeypatch):
    from acp_gateway import update_bootstrap as bootstrap

    cfg = config(tmp_path)
    monkeypatch.setattr(
        bootstrap, "installation_info", lambda: {"manager": "unmanaged", "source": "editable"}
    )
    monkeypatch.setattr(bootstrap, "ensure_companion", lambda p: pytest.fail("auto install"))
    assert not bootstrap.ensure_updates(cfg, role="connector", target="home").ready
    local = LocalUpdates(cfg, role="connector", target="home")
    assert not local.path.exists()
    journal = Journal(local.path)
    try:
        journal.set_worker(
            {
                "role": "connector",
                "backend": "git",
                "target": "home",
                "scope": local.git_scope(),
                "published": time.time(),
            }
        )
        assert bootstrap.ensure_updates(cfg, role="connector", target="home").ready
        assert not bootstrap.ensure_updates(cfg, role="connector", target="other").ready
    finally:
        journal.close()


def test_admission_reads_one_worker_snapshot(tmp_path, monkeypatch):
    from acp_gateway.connectors.protocol import UpdateRequest

    local = LocalUpdates(config(tmp_path), role="connector", target="home", idle_check=lambda: True)
    journal = Journal(local.path)
    try:
        journal.set_worker(
            {
                "role": "connector",
                "backend": "git",
                "scope": local.git_scope(),
                "target": "home",
                "published": time.time(),
            }
        )
        calls = []
        original = Journal.worker

        def observe(self):
            calls.append(self)
            return original(self)

        monkeypatch.setattr(Journal, "worker", observe)
        request = UpdateRequest(
            request=uuid4(),
            epoch=uuid4(),
            operation=uuid4(),
            action="execute",
            actor="owner",
            current_version="0.2.8",
            target_version="0.2.9",
            expires=time.time() + 180,
        )
        assert local.request(request).status == "queued"
        assert len(calls) == 1
    finally:
        journal.close()
