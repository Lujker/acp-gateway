"""Independent updater argv, result correlation, rollback and no replay."""

import json
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from acp_gateway import remote_update_worker as worker
from acp_gateway.update_journal import Journal
from fake_update_engine import FakeUpdateEngine


@pytest.fixture
def row():
    return {
        "id": uuid4().hex,
        "role": "dispatcher",
        "target": "dispatcher",
        "version": "0.3.0",
        "current_version": "0.2.0",
        "expires": time.time() + 120,
    }


@pytest.fixture
def native(tmp_path):
    return {
        "version": 1,
        "backend": "uv",
        "role": "dispatcher",
        "target": "dispatcher",
        "spool_dir": str(tmp_path / "spool"),
        "result_dir": str(tmp_path / "results"),
        "entry": str(tmp_path / "bin" / "acpgw"),
        "config": str(tmp_path / "config.yaml"),
        "env_file": str(tmp_path / "private.env"),
    }


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_uv_handoff_pins_version_and_correlates_exact_result(native, row, monkeypatch, status):
    commands = []

    def invoke(command, **kwargs):
        commands.append(command)
        root = Path(native["result_dir"])
        root.mkdir()
        (root / (row["id"] + ".service-result.json")).write_text(
            json.dumps(
                {
                    "operation_id": row["id"],
                    "status": status,
                }
            )
        )

    monkeypatch.setattr(worker, "invoke", invoke)
    monkeypatch.setattr(worker, "version_info", lambda p: {"version": row["version"]})
    result = worker.uv_update(native, row)
    assert result[0] == status
    assert commands == [
        [
            native["entry"],
            "--config",
            native["config"],
            "--env-file",
            native["env_file"],
            "update",
            "--with-services",
            "--service-role",
            "gateway",
            "--version",
            "0.3.0",
            "--operation-id",
            row["id"],
        ]
    ]


def test_unrelated_success_result_cannot_complete_operation(native, row, monkeypatch):
    root = Path(native["result_dir"])
    root.mkdir()
    (root / (row["id"] + ".service-result.json")).write_text(
        json.dumps({"operation_id": uuid4().hex, "status": "succeeded"})
    )
    assert worker.result_for(native, row) is None


@pytest.mark.parametrize("kind", ["timeout", "lost_result"])
def test_uncertain_native_handoff_never_reports_known_failure(native, row, monkeypatch, kind):
    monkeypatch.setattr(worker, "connector_preflight", lambda _: "")
    monkeypatch.setattr(
        worker,
        "version_info",
        lambda p: {"version": "0.2.0", "manager": "uv", "source": "registry"},
    )

    def fail(p, r):
        if kind == "timeout":
            raise subprocess.TimeoutExpired(["fixed-entry"], 1)
        raise ValueError("private details")

    monkeypatch.setattr(worker, "uv_update", fail)
    assert worker.execute(native, row) == ("unknown", "unknown")


@pytest.mark.parametrize(
    "patch,expected",
    [
        ({"state": "stopped"}, "connector_stopped"),
        ({"state": "unknown"}, "activity_unknown"),
        ({"running_sessions": 2}, "busy"),
        ({"uncertain_sessions": 1}, "activity_uncertain"),
        ({"reserved": True}, "maintenance_reserved"),
        ({"unsupported_agents": 1}, "agent_unsupported"),
        ({}, ""),
    ],
)
def test_connector_preflight_returns_only_safe_codes(native, monkeypatch, patch, expected):
    status = {
        "state": "running",
        "reserved": False,
        "pending_requests": 0,
        "pending_approvals": 0,
        "running_sessions": 0,
        "uncertain_sessions": 0,
        "opening": 0,
        "unsupported_agents": 0,
    }
    status.update(patch)
    monkeypatch.setattr(worker, "cli", lambda *args, **kwargs: json.dumps(status))
    assert worker.connector_preflight(native) == expected


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "{}",
        '{"state":"running","reserved":false,"running_sessions":true}',
        '{"state":"running","reserved":false,"running_sessions":-1}',
    ],
)
def test_connector_preflight_rejects_malformed_activity(native, monkeypatch, payload):
    monkeypatch.setattr(worker, "cli", lambda *args, **kwargs: payload)
    assert worker.connector_preflight(native) == "activity_unknown"


def test_execute_refuses_failed_preflight_without_handoff(native, row, monkeypatch):
    native["role"] = row["role"] = "connector"
    monkeypatch.setattr(
        worker,
        "version_info",
        lambda _: {"version": "0.2.0", "manager": "uv", "source": "registry"},
    )
    monkeypatch.setattr(worker, "connector_preflight", lambda _: "activity_uncertain")
    monkeypatch.setattr(worker, "uv_update", lambda *_: pytest.fail("unexpected handoff"))
    assert worker.execute(native, row) == ("failed", "activity_uncertain")


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"reserved": True},
        {"unsupported_agents": 1},
        {"running_sessions": 1},
        {"uncertain_sessions": 1},
        {"running_sessions": 1, "uncertain_sessions": 1},
    ],
)
def test_worker_and_maintenance_activity_classification_agree(native, monkeypatch, change):
    from acp_gateway.connectors.maintenance import activity_reason

    status = {
        "state": "running",
        "reserved": False,
        "pending_requests": 0,
        "pending_approvals": 0,
        "running_sessions": 0,
        "uncertain_sessions": 0,
        "opening": 0,
        "unsupported_agents": 0,
    }
    status.update(change)
    monkeypatch.setattr(worker, "cli", lambda *args, **kwargs: json.dumps(status))
    expected = {
        "idle": "",
        "reserved": "maintenance_reserved",
        "unsupported": "agent_unsupported",
        "busy": "busy",
        "uncertain": "activity_uncertain",
    }
    assert worker.connector_preflight(native) == expected[activity_reason(status)]


@pytest.fixture
def docker(native, tmp_path):
    policy = {
        **native,
        "backend": "docker",
        "docker": "/usr/bin/docker",
        "service": "gateway",
        "project_dir": str(tmp_path),
        "compose_files": [str(tmp_path / "compose.yaml")],
        "override_file": str(tmp_path / "image.json"),
        "work_dir": str(tmp_path / "private-backups"),
        "database": str(tmp_path / "gateway.db"),
        "container_spool": "/data/update-spool",
        "images": {"0.3.0": "sha256:" + "a" * 64},
    }
    with closing(sqlite3.connect(policy["database"])) as conn, conn:
        conn.execute("CREATE TABLE evidence(value TEXT)")
        conn.execute("INSERT INTO evidence VALUES ('before')")
    Path(policy["spool_dir"]).mkdir()
    return policy


@pytest.mark.parametrize("healthy", [True, False])
def test_docker_update_preserves_volumes_and_rolls_back_database_on_health_failure(
    docker, row, monkeypatch, healthy
):
    engine = FakeUpdateEngine(docker)
    commands, starts = engine.commands, []
    original_start = worker.docker_start

    def start(policy):
        original_start(policy)
        starts.append(json.loads(Path(policy["override_file"]).read_text()))
        if len(starts) == 1:
            with sqlite3.connect(policy["database"]) as conn:
                conn.execute("UPDATE evidence SET value='after'")
                conn.execute("PRAGMA user_version=42")

    def health(policy, version):
        if version == "0.3.0" and not healthy:
            raise ValueError("unhealthy")

    monkeypatch.setattr(worker, "invoke", engine)
    monkeypatch.setattr(worker, "docker_start", start)
    monkeypatch.setattr(worker, "docker_health", health)
    result = worker.docker_update(docker, row)
    assert result == (("succeeded", "") if healthy else ("failed", "rolled_back"))
    assert len(starts) == (1 if healthy else 2)
    assert starts[0]["services"]["gateway"]["image"] == "sha256:" + "a" * 64
    if not healthy:
        assert starts[1]["services"]["gateway"]["image"] == "sha256:" + "c" * 64
    with sqlite3.connect(docker["database"]) as conn:
        assert conn.execute("SELECT value FROM evidence").fetchone()[0] == (
            "after" if healthy else "before"
        )
        assert conn.execute("PRAGMA user_version").fetchone()[0] == (42 if healthy else 0)
    assert all("down" not in cmd and "--remove-orphans" not in cmd for cmd in commands)


def test_docker_timeout_does_not_launch_competing_rollback(docker, row, monkeypatch):
    monkeypatch.setattr(worker, "invoke", FakeUpdateEngine(docker))
    monkeypatch.setattr(
        worker,
        "docker_start",
        lambda p: (_ for _ in ()).throw(subprocess.TimeoutExpired("compose", 1)),
    )
    assert worker.docker_update(docker, row) == ("unknown", "unknown")
    value = json.loads(Path(docker["override_file"]).read_text())
    assert value["services"]["gateway"]["image"] == "sha256:" + "a" * 64


@pytest.mark.parametrize("kind", ["expired", "downgrade", "stale", "unmanaged"])
def test_preflight_denials_never_invoke_installer(native, row, monkeypatch, kind):
    info = {"version": "0.2.0", "manager": "uv", "source": "registry"}
    if kind == "expired":
        row["expires"] = 0
    elif kind == "downgrade":
        row["version"] = "0.1.0"
    elif kind == "stale":
        info["version"] = "0.2.1"
    else:
        info["manager"] = "unmanaged"
    monkeypatch.setattr(worker, "version_info", lambda p: info)
    monkeypatch.setattr(worker, "uv_update", lambda *a: pytest.fail("unexpected installation"))
    assert worker.execute(native, row)[0] == "failed"


def test_companion_restart_does_not_replay_claimed_operation(native, row, monkeypatch):
    journal = Journal(Path(native["spool_dir"]) / "operations.db")
    journal.create(
        key=row["id"],
        actor="owner",
        role=row["role"],
        target=row["target"],
        version=row["version"],
        current_version=row["current_version"],
        binding="local",
        expires=row["expires"],
        status="running",
    )
    journal.close()
    monkeypatch.setattr(
        worker,
        "version_info",
        lambda p: {"version": "0.2.0", "manager": "uv", "source": "registry"},
    )
    monkeypatch.setattr(worker, "execute", lambda *a: pytest.fail("replayed installer"))
    monkeypatch.setattr(worker, "result_for", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        worker.run(native)
    journal = Journal(Path(native["spool_dir"]) / "operations.db")
    assert journal.get(row["id"])["status"] == "unknown"
    journal.close()


@pytest.mark.parametrize(
    "image", ["repo:latest", "repo:0.3.0", "$(private)", "https://user:password@host"]
)
def test_policy_rejects_mutable_or_arbitrary_docker_targets(docker, tmp_path, image):
    docker["images"] = {"0.3.0": image}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(docker))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        worker.load_policy(path)


@pytest.mark.parametrize("value", ["../outside", "-option", "private/../../file", "a" * 33])
def test_mailbox_identity_is_validated_before_host_paths_or_commands(
    docker, row, monkeypatch, value
):
    row["id"] = value
    monkeypatch.setattr(
        worker, "invoke", lambda *a, **kw: pytest.fail("host command from invalid mailbox")
    )
    assert worker.docker_update(docker, row) == ("failed", "conflict")
    with pytest.raises(ValueError):
        worker.result_for(docker, row)


def test_official_delivery_pulls_only_pinned_published_image(docker, row, monkeypatch):
    docker.update(images={}, delivery="official")
    image = "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64
    engine = FakeUpdateEngine(docker)
    commands = engine.commands
    monkeypatch.setattr(worker, "official_image", lambda version: image, raising=False)
    monkeypatch.setattr(worker, "invoke", engine)
    monkeypatch.setattr(worker, "docker_health", lambda policy, version: None)
    assert worker.docker_update(docker, row) == ("succeeded", "")
    assert commands[0] == [docker["docker"], "image", "pull", image]
    assert (
        json.loads(Path(docker["override_file"]).read_text())["services"]["gateway"]["image"]
        == image
    )
    assert not any(":0.3.0" in arg for command in commands for arg in command)


def test_staged_refresh_checks_all_hashes_before_replacing_any_live_helper(tmp_path):
    from acp_gateway import update_bootstrap
    from acp_gateway.updater_service import runtime_path

    path = tmp_path / "updater.json"
    runtime = runtime_path(path)
    runtime.mkdir()
    (runtime / "worker.py").write_text("old")
    staged = update_bootstrap.stage_runtime(path)
    (staged / "update_journal.py").write_text("tampered")
    with pytest.raises(ValueError, match="digest"):
        worker.install_staged_runtime(runtime, tmp_path / "spool")
    assert (runtime / "worker.py").read_text() == "old"
    update_bootstrap.stage_runtime(path)
    assert worker.install_staged_runtime(runtime, tmp_path / "spool")
    assert (runtime / "worker.py").read_text() != "old"
    assert not staged.exists()


@pytest.mark.parametrize("backend", ["uv", "docker"])
def test_runtime_refresh_uses_only_new_exact_official_package(
    native, row, tmp_path, monkeypatch, backend
):
    native.update(backend=backend, auto_refresh=True, refresh_tool="/usr/bin/uv")
    commands = []
    monkeypatch.setattr(worker, "invoke", lambda command, **kwargs: commands.append(command) or "")
    path = tmp_path / "updater.json"
    assert worker.refresh_after_update(native, row, path)
    if backend == "uv":
        assert commands == [
            [
                native["entry"],
                "--config",
                native["config"],
                "--env-file",
                native["env_file"],
                "updater",
                "--policy",
                str(path),
                "stage-runtime",
            ]
        ]
    else:
        assert commands == [
            [
                "/usr/bin/uv",
                "tool",
                "run",
                "--python",
                "3.12",
                "--from",
                "acp-gateway==0.3.0",
                "acpgw",
                "updater",
                "--policy",
                str(path),
                "stage-runtime",
            ]
        ]


def test_success_is_saved_before_runtime_refresh_and_worker_releases_lease(
    native, row, tmp_path, monkeypatch
):
    from acp_gateway.maintenance_worker import lease

    native["auto_refresh"] = True
    journal = Journal(Path(native["spool_dir"]) / "operations.db")
    journal.create(
        key=row["id"],
        actor="owner",
        role=row["role"],
        target=row["target"],
        version=row["version"],
        current_version=row["current_version"],
        binding="local",
        expires=row["expires"],
        status="queued",
    )
    seen = []

    def refresh(policy, operation, path):
        seen.append(journal.get(row["id"])["status"])
        return True

    monkeypatch.setattr(worker, "refresh_after_update", refresh)
    monkeypatch.setattr(worker, "execute", lambda *args: ("succeeded", ""))
    monkeypatch.setattr(
        worker, "version_info", lambda *args: {"manager": "uv", "source": "registry"}
    )
    assert worker.run(native, policy_path=tmp_path / "updater.json") is True
    assert seen == ["succeeded"]
    assert journal.worker()["published"] == 0
    with lease(Path(native["spool_dir"]) / "worker.lock", exclusive=True):
        assert not journal.unfinished()
    journal.close()


def test_image_pin_preserves_host_env_and_survives_ordinary_compose_recreate(docker, tmp_path):
    env = tmp_path / ".env"
    env.write_bytes(b"ACPGW_UID=1000\nPRIVATE=do-not-change\n")
    docker["image_env"] = str(env)
    image = "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64
    worker.image_override(docker, image)
    assert (
        env.read_bytes()
        == b"ACPGW_UID=1000\nPRIVATE=do-not-change\nACPGW_IMAGE=" + image.encode() + b"\n"
    )
    compose = Path(__file__).resolve().parents[2] / "deploy/docker/compose.yaml"
    assert "${ACPGW_IMAGE:-acpgw:local}" in compose.read_text()


@pytest.mark.parametrize(
    "change",
    [
        {"delivery": "https://untrusted.invalid"},
        {"auto_refresh": "yes"},
        {"auto_refresh": True, "refresh_tool": "relative/uv"},
        {"image_env": "relative/.env"},
    ],
)
def test_delivery_policy_cannot_smuggle_a_source_or_relative_host_path(docker, tmp_path, change):
    docker.update(change)
    path = tmp_path / "updater.json"
    path.write_text(json.dumps(docker))
    path.chmod(0o600)
    with pytest.raises(ValueError):
        worker.load_policy(path)


def test_slow_artifact_delivery_cannot_mutate_after_confirmation_deadline(docker, row, monkeypatch):
    docker.update(images={}, delivery="official")
    image = "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64
    commands = []
    monkeypatch.setattr(worker, "official_image", lambda version: image)

    def invoke(command, **kwargs):
        commands.append(command)
        if "pull" in command:
            row["expires"] = 0
        return ""

    monkeypatch.setattr(worker, "invoke", invoke)
    assert worker.docker_update(docker, row) == ("failed", "expired")
    assert not Path(docker["override_file"]).exists()
    assert not any("prepare" in command or "up" in command for command in commands)


def test_missing_staged_runtime_requests_service_recovery_not_clean_worker_exit(
    native, monkeypatch
):
    monkeypatch.setattr(worker.sys, "argv", ["worker.py", "/private/updater.json"])
    monkeypatch.setattr(worker, "load_policy", lambda path: native)
    monkeypatch.setattr(worker, "run", lambda *args, **kwargs: True)
    monkeypatch.setattr(worker, "install_staged_runtime", lambda *args: False)
    assert worker.main() == 1


@pytest.mark.parametrize("action", ["publish", "apply"])
def test_staged_helper_publication_and_swap_share_a_private_lease(tmp_path, action):
    from acp_gateway import update_bootstrap
    from acp_gateway.maintenance_worker import lease
    from acp_gateway.updater_service import runtime_path

    path = tmp_path / "updater.json"
    runtime = runtime_path(path)
    runtime.mkdir()
    (runtime / "worker.py").write_text("old")
    staged = update_bootstrap.stage_runtime(path)
    with (
        lease(runtime.with_name(runtime.name + ".stage.lock"), exclusive=True),
        pytest.raises(ValueError, match="in use"),
    ):
        if action == "publish":
            update_bootstrap.stage_runtime(path)
        else:
            worker.install_staged_runtime(runtime, tmp_path / "spool")
    assert (runtime / "worker.py").read_text() == "old"
    assert staged.is_dir()


@pytest.mark.parametrize("stage", ["inspect", "backup", "swapped"])
def test_docker_rechecks_deadline_and_identity_before_replacement(docker, row, monkeypatch, stage):
    engine = FakeUpdateEngine(docker)
    calls = engine.commands

    def invoke(command, **kwargs):
        response = engine(command, **kwargs)
        if stage == "swapped" and "ps" in command and sum("ps" in c for c in calls) > 1:
            return "d" * 64
        if (stage == "inspect" and "{{.Image}}" in command) or (
            stage == "backup" and "prepare" in command
        ):
            row["expires"] = 0
        return response

    monkeypatch.setattr(worker, "invoke", invoke)
    result = worker.docker_update(docker, row)
    assert result == ("failed", "stale" if stage == "swapped" else "expired")
    assert not Path(docker["override_file"]).exists()
    assert not any("up" in cmd or "stop" in cmd for cmd in calls)
    assert any("resume" in cmd for cmd in calls) == (stage != "inspect")


@pytest.mark.parametrize(
    "bad",
    [
        "wrong_db",
        "wrong_source",
        "readonly",
        "extra",
        "live",
        "command",
        "entrypoint",
        "wrong_pin",
        "valid",
    ],
)
def test_standard_host_checks_compose_and_running_mounts_before_stop(
    docker, row, monkeypatch, tmp_path, bad
):
    state = tmp_path / "state"
    state.mkdir()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    database = state / "gateway.db"
    if bad != "wrong_db":
        Path(docker["database"]).replace(database)
        docker["database"] = str(database)
    docker.update(
        auto_refresh=True,
        delivery="official",
        image_env=str(tmp_path / ".env"),
        spool_dir=str(state / "update-spool"),
    )
    Path(docker["spool_dir"]).mkdir()
    volumes = [
        {"type": "bind", "source": str(state), "target": "/data"},
        {"type": "bind", "source": str(runtime), "target": "/config", "read_only": True},
    ]
    live = [
        {"Type": "bind", "Source": str(state), "Destination": "/data", "RW": True},
        {"Type": "bind", "Source": str(runtime), "Destination": "/config", "RW": False},
    ]
    if bad == "wrong_source":
        volumes[0]["source"] = str(tmp_path / "another")
    if bad == "readonly":
        volumes[0]["read_only"] = True
    if bad == "extra":
        volumes.append({"type": "bind", "source": str(tmp_path), "target": "/data/update-spool"})
    if bad == "live":
        live[0]["Source"] = str(tmp_path / "other")

    engine = FakeUpdateEngine(docker)
    commands = engine.commands

    def invoke(command, **kwargs):
        response = engine(command, **kwargs)
        if "config" in command:
            service = {"volumes": volumes, "image": docker["images"]["0.3.0"]}
            if bad in {"entrypoint", "command"}:
                service[bad] = ["example"]
            if bad == "wrong_pin":
                service["image"] = "another-image:tag"
            return json.dumps({"services": {"gateway": service}})
        if "{{json .Mounts}}" in command:
            return json.dumps(live)
        return response

    monkeypatch.setattr(worker, "invoke", invoke)
    monkeypatch.setattr(worker, "docker_health", lambda *a: None)
    if bad == "valid":
        assert worker.docker_update(docker, row) == ("succeeded", "")
        assert any("up" in c for c in commands)
    else:
        assert worker.docker_update(docker, row) == ("failed", "stale")
        assert not any("stop" in c or "up" in c for c in commands)
        assert any("prepare" in c for c in commands) == (bad == "wrong_pin")
        assert not engine.reserved
        assert not Path(docker["override_file"]).exists()


@pytest.mark.parametrize("failure", ["duplicate", "second_file"])
def test_failed_image_settings_never_stop_the_original_gateway(
    docker, row, monkeypatch, tmp_path, failure
):
    env = tmp_path / ".env"
    docker["image_env"] = str(env)
    original = b"ACPGW_UID=1000\nACPGW_IMAGE=original\n"
    if failure == "duplicate":
        original += b"ACPGW_IMAGE=also-original\n"
    env.write_bytes(original)
    override = Path(docker["override_file"])
    override.write_bytes(b'{"services":{}}\n')
    commands = []

    def invoke(cmd, **kwargs):
        commands.append(cmd)
        if "ps" in cmd:
            return "b" * 64
        if "{{.Image}}" in cmd:
            return "sha256:" + "c" * 64
        if "image" in cmd and "{{.Id}}" in cmd:
            return "sha256:" + "a" * 64
        if "image" in cmd and "--format" in cmd:
            return "1"
        if "inspect" in cmd:
            return "old-start true"
        if "status" in cmd:
            return '{"reserved":true}'
        return ""

    monkeypatch.setattr(worker, "invoke", invoke)
    real_replace = Path.replace

    def replace(src, dest):
        if dest == override and failure == "second_file":
            raise OSError("second pin cannot be written")
        return real_replace(src, dest)

    monkeypatch.setattr(Path, "replace", replace)
    assert worker.docker_update(docker, row) == ("failed", "failed")
    assert not any("stop" in cmd or "up" in cmd for cmd in commands)
    assert any("resume" in cmd for cmd in commands)
    assert env.read_bytes() == original and override.read_bytes() == b'{"services":{}}\n'
    assert not (Path(docker["spool_dir"]) / "docker-startup.hold").exists()


@pytest.mark.parametrize(
    "event",
    [
        "restarted",
        "unsupported",
        "missing_proof",
        "lost_hold",
        "cleanup",
        "late_error",
        "busy_database",
        "wrong_image",
        "restarted_during_check",
        "restarted_after_release",
    ],
)
def test_docker_can_only_restore_an_exclusively_held_candidate(docker, row, monkeypatch, event):
    """No agent, Docker or server process. The candidate writes to a real database."""
    commands = []
    hold = Path(docker["spool_dir"]) / "docker-startup.hold"
    old, new = "b" * 64, "d" * 64
    process = old
    stopped = set()
    reserved = False

    def invoke(cmd, **kwargs):
        nonlocal process, reserved
        commands.append(cmd)
        if "ps" in cmd:
            return process if process not in stopped else ""
        if "image" in cmd and "{{.Id}}" in cmd:
            return "sha256:" + "a" * 64
        if "image" in cmd and "--format" in cmd:
            return "0" if event == "unsupported" else "1"
        if "{{.Image}}" in cmd:
            return "sha256:" + ("a" if process == new and event != "wrong_image" else "c") * 64
        if "inspect" in cmd:
            changed = (reserved and event == "restarted") or (
                process == new
                and (
                    (event == "restarted_during_check" and checked)
                    or (event == "restarted_after_release" and not hold.exists())
                )
            )
            stamp = "changed" if changed else cmd[-1][:3]
            return stamp + (" false" if cmd[-1] in stopped else " true")
        if "prepare" in cmd:
            reserved = True
        if "stop" in cmd:
            stopped.add(cmd[-1])
        if "up" in cmd:
            process = new
            with closing(sqlite3.connect(docker["database"])) as conn, conn:
                conn.execute("UPDATE evidence SET value='new-data'")
        if "maintenance" in cmd and "status" in cmd:
            held = process == new and hold.exists()
            if held and event == "missing_proof":
                return '{"reserved":false}'
            if held and event == "lost_hold":
                hold.unlink()
            return json.dumps(
                {"reserved": process == old or held, "docker_hold": row["id"] if held else None}
            )
        return ""

    checked = False

    def health(policy, version):
        nonlocal checked
        checked = True
        if event in {"missing_proof", "lost_hold", "busy_database"} or (
            event == "late_error" and not hold.exists()
        ):
            raise ValueError("unhealthy")

    original = Path.unlink

    def fail_cleanup(path, *args, **kwargs):
        if event == "cleanup" and path.name == "reservation-" + row["id"] + ".json":
            raise OSError("old reservation cleanup failed")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    monkeypatch.setattr(worker, "docker_health", health)
    monkeypatch.setattr(worker, "invoke", invoke)
    real_lease = worker.lease

    def lease(*args, **kwargs):
        if event == "busy_database" and process == new:
            raise ValueError("database still owned")
        return real_lease(*args, **kwargs)

    monkeypatch.setattr(worker, "lease", lease)
    result = worker.docker_update(docker, row)
    if event in {"restarted", "unsupported"}:
        assert result[0] == "failed" and not stopped and process == old
        return
    if event == "cleanup":
        assert result == ("succeeded", "")
    else:
        assert result == ("unknown", "unknown")
    assert sum("up" in cmd for cmd in commands) == 1
    assert (new in stopped) == (event == "busy_database")
    with closing(sqlite3.connect(docker["database"])) as conn:
        assert conn.execute("SELECT value FROM evidence").fetchone() == ("new-data",)


@pytest.mark.parametrize("event", ["copy", "expiry", "foreign_owner"])
def test_failed_snapshot_preserves_data_and_only_restarts_the_same_original_if_safe(
    docker, row, monkeypatch, event
):
    engine = FakeUpdateEngine(docker)
    monkeypatch.setattr(worker, "invoke", engine)
    monkeypatch.setattr(worker, "docker_health", lambda p, v: None)
    pins = Path(docker["override_file"])
    pins.write_bytes(b'{"services":{}}\n')

    def snapshot(*a):
        assert engine.original in engine.stopped
        if event == "expiry":
            row["expires"] = 0
            return
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(worker, "_copy_database", snapshot)
    if event == "foreign_owner":
        with worker.lease(Path(docker["database"]).parent / "daemon.lock", exclusive=True):
            assert worker.docker_update(docker, row) == ("unknown", "unknown")
        assert not any("start" in c for c in engine.commands)
        assert engine.hold.exists()
    else:
        assert worker.docker_update(docker, row) == (
            "failed",
            "expired" if event == "expiry" else "failed",
        )
        assert sum("start" in c for c in engine.commands) == 1
        assert pins.read_bytes() == b'{"services":{}}\n'
        assert not engine.hold.exists()
    assert not any("up" in c for c in engine.commands)
    with closing(sqlite3.connect(docker["database"])) as conn:
        assert conn.execute("SELECT value FROM evidence").fetchone() == ("before",)
