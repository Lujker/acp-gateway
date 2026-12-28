"""Independent stdlib updater. Policy is local; requests contain no executable paths."""

import hashlib
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path
from uuid import uuid4

if __package__:
    from acp_gateway.maintenance_worker import lease
    from acp_gateway.update_delivery import official_image
    from acp_gateway.update_journal import Journal
else:
    from update_delivery import official_image
    from update_journal import Journal
    from update_lock import lease

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
IMAGE = re.compile(r"(?:[a-zA-Z0-9._:/-]{1,255}@)?sha256:[a-f0-9]{64}\Z")
OPERATION = re.compile(r"[a-f0-9]{32}\Z")


class RecoveryUnknown(ValueError):
    """Admission or recovery did not acknowledge completion; never replay."""


def git_scope(checkout, config, env_file):
    paths = [os.path.normcase(str(Path(p).resolve())) for p in (checkout, config, env_file)]
    return hashlib.sha256(json.dumps(paths).encode("utf-8")).hexdigest()


def valid_intent(policy, row):
    binding = row.get("binding", "")
    if policy.get("backend") == "git":
        if not isinstance(binding, str) or not binding.startswith("git:" + policy["scope"] + ":"):
            return False
    elif isinstance(binding, str) and binding.startswith("git:"):
        return False
    return bool(
        isinstance(row.get("id"), str)
        and OPERATION.fullmatch(row["id"])
        and row.get("role") == policy["role"]
        and row.get("target") == policy["target"]
        and all(
            isinstance(row.get(key), str) and len(row[key]) <= 64 and VERSION.fullmatch(row[key])
            for key in ("version", "current_version")
        )
        and type(row.get("expires")) in {float, int}
        and math.isfinite(row["expires"])
    )


def read_json(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_size > 65536:
        raise ValueError("Invalid updater JSON file")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Updater JSON must be an object")
    return value


def load_policy(path):
    path = Path(path)
    if sys.platform == "win32":
        if __package__:
            from acp_gateway.windows_acl import check_private_paths, ensure_private_directory
        else:
            from windows_acl import check_private_paths, ensure_private_directory

        check_private_paths([path], directories=[path.parent], purpose="Updater policy")
    if os.name == "posix" and (path.stat().st_mode & 0o022 or path.parent.stat().st_mode & 0o022):
        raise ValueError("Updater policy and its directory must not be writable by other users")
    policy = read_json(path)
    if (
        type(policy.get("version")) is not int
        or policy.get("version") != 1
        or policy.get("backend") not in {"uv", "docker", "git"}
        or policy.get("role") not in {"dispatcher", "connector"}
        or not isinstance(policy.get("target"), str)
        or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", policy.get("target", ""))
    ):
        raise ValueError("Invalid updater policy")
    if type(policy.get("auto_refresh", False)) is not bool or policy.get(
        "delivery", "local"
    ) not in {"local", "official"}:
        raise ValueError("Invalid updater delivery policy")
    required = ["spool_dir", "config", "env_file"]
    if "image_env" in policy:
        required.append("image_env")
    if policy["backend"] == "docker" and policy.get("auto_refresh"):
        required.append("refresh_tool")
    required += {
        "uv": ["entry", "result_dir"],
        "git": ["entry", "python", "git", "uv", "checkout"],
        "docker": [
            "docker",
            "project_dir",
            "override_file",
            "database",
            "work_dir",
            "container_spool",
        ],
    }[policy["backend"]]
    if any(
        not isinstance(policy.get(key), str) or not Path(policy[key]).is_absolute()
        for key in required
    ):
        raise ValueError("Updater policy requires absolute local paths")
    if policy["backend"] == "docker":
        if policy["role"] != "dispatcher" or sys.platform != "linux":
            raise ValueError("Docker updater supports Linux dispatchers only")
        files, images = policy.get("compose_files"), policy.get("images")
        if (
            not isinstance(files, list)
            or not 1 <= len(files) <= 8
            or any(not isinstance(p, str) or not Path(p).is_absolute() for p in files)
            or not isinstance(policy.get("service"), str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", policy.get("service", ""))
            or not isinstance(images, dict)
            or len(images) > 100
            or any(
                not VERSION.fullmatch(v) or not isinstance(i, str) or not IMAGE.fullmatch(i)
                for v, i in images.items()
            )
        ):
            raise ValueError("Docker policy requires compose files and immutable version images")
        if policy["override_file"] in files:
            raise ValueError("Updater override must be separate from base compose files")
    elif sys.platform not in {"linux", "win32"}:
        raise ValueError("Native updater currently supports Linux and Windows")
    if policy["backend"] == "git":
        root = Path(policy["checkout"])
        win = sys.platform == "win32"
        commands = root / ".venv" / ("Scripts" if win else "bin")
        if (
            policy["role"] != "connector"
            or not isinstance(policy.get("origin"), str)
            or root.resolve() != root
            or (root / ".venv").resolve() != root / ".venv"
            or Path(policy["entry"]) != commands / ("acpgw.exe" if win else "acpgw")
            or Path(policy["python"]) != commands / ("python.exe" if win else "python")
        ):
            raise ValueError("Invalid editable connector policy")
        policy["scope"] = git_scope(root, policy["config"], policy["env_file"])
        policy["policy_file"] = str(path.absolute())
    if sys.platform == "win32":
        ensure_private_directory(Path(policy["spool_dir"]))
    return policy


def invoke(command, *, capture=False, timeout=900):
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(  # noqa: S603 — validated local policy argv, no shell
            command,
            stdin=subprocess.DEVNULL,
            stdout=output if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if result.returncode:
            raise ValueError("Updater subprocess failed")
        if not capture:
            return ""
        output.seek(0)
        contents = output.read(65537)
        if len(contents) > 65536:
            raise ValueError("Updater subprocess output exceeded its limit")
        return contents.decode("utf-8")


def compose(policy):
    command = [policy["docker"], "compose", "--project-directory", policy["project_dir"]]
    for path in [*policy["compose_files"], policy["override_file"]]:
        command += ["-f", path]
    return command


def cli(policy, *arguments, capture=False):
    prefix = (
        [policy["entry"]]
        if policy["backend"] in {"uv", "git"}
        else [*compose(policy), "exec", "-T", "--interactive=false", policy["service"], "acpgw"]
    )
    return invoke(
        [*prefix, "--config", policy["config"], "--env-file", policy["env_file"], *arguments],
        capture=capture,
        timeout=30,
    )


def version_info(policy):
    value = json.loads(cli(policy, "version", "--json", capture=True))
    if not isinstance(value, dict):
        raise ValueError("Invalid installation version report")
    return value


def result_for(policy, row):
    if not isinstance(row.get("id"), str) or not OPERATION.fullmatch(row["id"]):
        raise ValueError("Invalid update operation identity")
    path = Path(policy["result_dir"]) / (row["id"] + ".service-result.json")
    if not path.is_file():
        return None
    value = read_json(path)
    if value.get("operation_id") != row["id"]:
        return None
    if value.get("status") == "failed":
        return "failed", "failed"
    if value.get("status") == "succeeded" and version_info(policy).get("version") == row["version"]:
        return "succeeded", ""
    return None


def uv_update(policy, row):
    command = [
        policy["entry"],
        "--config",
        policy["config"],
        "--env-file",
        policy["env_file"],
        "update",
        "--with-services",
        "--service-role",
        "connector" if policy["role"] == "connector" else "gateway",
        "--version",
        row["version"],
        "--operation-id",
        row["id"],
    ]
    invoke(command)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        result = result_for(policy, row)
        if result is not None:
            return result
        time.sleep(0.5)
    return "unknown", "unknown"


def connector_preflight(policy):
    """Read the live, instance-fenced activity record; never forward raw output."""
    try:
        status = json.loads(
            cli(policy, "maintenance", "--role", "connector", "status", capture=True)
        )
        if not isinstance(status, dict):
            return "activity_unknown"
        if status.get("state") == "stopped":
            return "connector_stopped"
        fields = (
            "pending_requests",
            "pending_approvals",
            "running_sessions",
            "uncertain_sessions",
            "opening",
            "unsupported_agents",
        )
        if (
            status.get("state") != "running"
            or any(type(status.get(k)) is not int or status[k] < 0 for k in fields)
            or type(status.get("reserved")) is not bool
        ):
            return "activity_unknown"
        if status["reserved"]:
            return "maintenance_reserved"
        if status["unsupported_agents"]:
            return "agent_unsupported"
        if any(
            status[key] for key in fields if key not in {"uncertain_sessions", "unsupported_agents"}
        ):
            return "busy"
        if status["uncertain_sessions"]:
            return "activity_uncertain"
        return ""
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return "activity_unknown"


def _pin_bytes(path):
    if path.is_symlink() or not path.is_absolute():
        raise ValueError("Invalid Compose image settings path")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Invalid Compose image settings file")
    return path.read_bytes()


def _write_pin(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.chmod(0o600)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _restore_pins(originals):
    try:
        for path, data in reversed(list(originals.items())):
            _write_pin(path, data)
    except OSError as exc:
        raise RecoveryUnknown("Inspect the original Compose image settings") from exc


def image_override(policy, image):
    """Validate both destinations before writing. Retain the old bytes for recovery."""
    if not isinstance(image, str) or not IMAGE.fullmatch(image):
        raise ValueError("Image pin must be immutable")
    override = Path(policy["override_file"])
    replacements, originals = {}, {}
    if policy.get("image_env") is not None:
        env = Path(policy["image_env"])
        if env == override:
            raise ValueError("Compose settings require separate files")
        originals[env] = _pin_bytes(env)
        contents = originals[env] or b""
        lines = contents.splitlines(keepends=True)
        selected = [
            i
            for i, line in enumerate(lines)
            if re.match(rb"^\s*(?:export\s+)?ACPGW_IMAGE\s*=", line)
        ]
        if len(selected) > 1:
            raise ValueError("Ambiguous Compose image environment variable")
        pin = b"ACPGW_IMAGE=" + image.encode("ascii") + b"\n"
        if selected:
            lines[selected[0]] = pin
        else:
            if contents and not contents.endswith(b"\n"):
                lines.append(b"\n")
            lines.append(pin)
        replacements[env] = b"".join(lines)
    originals[override] = _pin_bytes(override)
    replacements[override] = json.dumps(
        {"services": {policy["service"]: {"image": image}}}
    ).encode()
    written = {}
    try:
        for path, data in replacements.items():
            _write_pin(path, data)
            written[path] = originals[path]
    except (OSError, ValueError):
        _restore_pins(written)
        raise
    return originals


def docker_start(policy):
    invoke(
        [
            *compose(policy),
            "up",
            "-d",
            "--no-build",
            "--no-deps",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "90",
            policy["service"],
        ],
        timeout=150,
    )


def docker_health(policy, version):
    if version_info(policy).get("version") != version:
        raise ValueError("Updated container version mismatch")
    cli(policy, "status", capture=True)


def _standard_mounts(policy, container, *, image=None):
    """Match the selected Compose layout and live bind mounts before reserving."""
    if not policy.get("auto_refresh") or policy.get("delivery") != "official":
        # Explicit legacy policies can have a separately reviewed volume layout.
        return True
    project = Path(policy["project_dir"])
    state, runtime = project / "state", project / "runtime"
    database = state / "gateway.db"
    if (
        state.resolve() != state
        or runtime.resolve() != runtime
        or database.is_symlink()
        or not database.is_file()
        or Path(policy["database"]) != database
        or Path(policy["spool_dir"]) != state / "update-spool"
        or (state / "update-spool").is_symlink()
        or policy["container_spool"] != "/data/update-spool"
    ):
        return False

    def matches(mounts, *, live):
        if not isinstance(mounts, list):
            return False
        expected = {"/data": (state, True), "/config": (runtime, False)}
        for mount in mounts:
            if not isinstance(mount, dict):
                return False
            kind = mount.get("Type" if live else "type")
            target = mount.get("Destination" if live else "target")
            if kind == "tmpfs" and target == "/tmp":  # noqa: S108 — container mount name only
                continue
            if kind != "bind" or not isinstance(target, str) or target not in expected:
                return False
            source, writable = expected.pop(target)
            actual = mount.get("Source" if live else "source")
            if not isinstance(actual, str) or Path(actual) != source:
                return False
            if live and mount.get("RW") is not writable:
                return False
            if not live and mount.get("read_only", False) is not (not writable):
                return False
        return not expected

    try:
        model = json.loads(
            invoke([*compose(policy), "config", "--format", "json"], capture=True, timeout=30)
        )
        service = model["services"][policy["service"]]
        if any(service.get(key) is not None for key in ("entrypoint", "command")):
            return False
        if image is not None and service.get("image") != image:
            return False
        if not matches(service["volumes"], live=False):
            return False
        mounts = json.loads(
            invoke(
                [policy["docker"], "inspect", "--format", "{{json .Mounts}}", container],
                capture=True,
                timeout=30,
            )
        )
        return matches(mounts, live=True)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def _container(policy):
    return invoke(
        [*compose(policy), "ps", "-q", policy["service"]], capture=True, timeout=30
    ).strip()


def _copy_database(source, destination):
    # sqlite3's normal connection context manager commits but does not close.
    # A busy database must not suspend the worker indefinitely.
    deadline = time.monotonic() + 90

    def check_time(*_):
        if time.monotonic() > deadline:
            raise TimeoutError("Update database snapshot timed out")

    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader,
        closing(sqlite3.connect(destination.as_uri() + "?mode=rw", uri=True)) as writer,
    ):
        reader.backup(writer, pages=256, progress=check_time)
        if writer.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("Update database integrity check failed")


def _started(policy, container, *, running=True):
    """The same container ID can name a different process after a restart."""
    if not re.fullmatch(r"[a-f0-9]{12,64}", container):
        raise ValueError("Invalid container identity")
    state = invoke(
        [
            policy["docker"],
            "inspect",
            "--format",
            "{{.State.StartedAt}} {{.State.Running}}",
            container,
        ],
        capture=True,
        timeout=30,
    ).split()
    if len(state) != 2 or state[1] != ("true" if running else "false"):
        raise ValueError("Unexpected container state")
    return state[0]


def _require_running(policy, container, started):
    if _container(policy) != container or _started(policy, container) != started:
        raise RecoveryUnknown("Container identity changed")


def _stop_selected(policy, container, started):
    _require_running(policy, container, started)
    invoke([policy["docker"], "stop", "--time", "30", container], timeout=60)
    if _started(policy, container, running=False) != started or _container(policy):
        raise RecoveryUnknown("Container changed during stop")


def _activity(policy):
    state = json.loads(cli(policy, "maintenance", "status", capture=True))
    if not isinstance(state, dict) or type(state.get("reserved")) is not bool:
        raise ValueError("Invalid Docker activity status")
    return state


def _check_hold(hold, operation):
    if (
        hold.is_symlink()
        or hold.stat().st_size != 32
        or hold.read_text(encoding="ascii") != operation
    ):
        raise RecoveryUnknown("Docker startup hold is unavailable")


def _release_hold(hold, operation):
    _check_hold(hold, operation)
    hold.unlink()


def _resume_original(policy, reservation):
    try:
        cli(policy, "maintenance", "resume", "--reservation-file", reservation)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RecoveryUnknown("Reservation release unacknowledged") from exc


def _wait_active(policy, version):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            state = _activity(policy)
        except subprocess.TimeoutExpired:
            raise
        except (ValueError, OSError):
            state = None
        if state is not None and not state["reserved"]:
            docker_health(policy, version)
            return
        time.sleep(0.5)
    raise RecoveryUnknown("The selected dispatcher did not confirm readiness")


def _replace_container(policy, row, container, started, old_image, target_id, hold, backup, pins):
    """After stop, any inconclusive outcome is unknown. A timeout never competes with Compose."""
    operation = row["id"]
    database = Path(policy["database"])
    lock = database.parent / "daemon.lock"
    _stop_selected(policy, container, started)
    # A busy lease means another dispatcher owns the database. Leave the
    # marker and any recovery files in place instead of racing that process.
    with lease(lock, exclusive=True):
        _check_hold(hold, operation)
        try:
            _copy_database(database, backup)
            snapshot_ok = True
        except (OSError, ValueError, sqlite3.Error):
            snapshot_ok = False
        expired = row["expires"] <= time.time()
        if not snapshot_ok or expired:
            # Nothing was migrated. Only the exact original can be restarted.
            if _container(policy) or _started(policy, container, running=False) != started:
                raise RecoveryUnknown("The stopped dispatcher changed during backup")
            _restore_pins(pins)
            _release_hold(hold, operation)
    if not snapshot_ok or expired:
        invoke([policy["docker"], "start", container], timeout=60)
        _wait_active(policy, row["current_version"])
        if _container(policy) != container:
            raise RecoveryUnknown("Unexpected dispatcher after backup failure")
        return "failed", "expired" if expired else "failed"

    try:
        docker_start(policy)
        healthy = True
    except subprocess.TimeoutExpired:
        raise
    except (OSError, ValueError):
        healthy = False

    candidate = _container(policy)
    if candidate == container:
        raise RecoveryUnknown("No distinct replacement container")
    candidate_started = _started(policy, candidate)
    if _running_image(policy, candidate) != target_id:
        raise RecoveryUnknown("Replacement image differs from the verified target")
    if healthy:
        try:
            docker_health(policy, row["version"])
        except subprocess.TimeoutExpired:
            raise
        except (OSError, ValueError):
            healthy = False
    current = _activity(policy)
    if not current["reserved"] or current.get("docker_hold") != operation:
        raise RecoveryUnknown("Replacement admission hold not confirmed")
    _check_hold(hold, operation)
    _require_running(policy, candidate, candidate_started)

    if not healthy:
        # Only an authenticated, still-held replacement can be rolled back.
        _stop_selected(policy, candidate, candidate_started)
        with lease(lock, exclusive=True):
            _check_hold(hold, operation)
            _copy_database(backup, database)
        image_override(policy, old_image)
        _release_hold(hold, operation)
        docker_start(policy)
        if _running_image(policy, _container(policy)) != old_image:
            raise RecoveryUnknown("Unexpected image after rollback")
        _wait_active(policy, row["current_version"])
        return "failed", "rolled_back"

    # Point of no return. Work may be admitted as soon as the hold disappears.
    _release_hold(hold, operation)
    _wait_active(policy, row["version"])
    _require_running(policy, candidate, candidate_started)
    return "succeeded", ""


def _running_image(policy, container):
    if not re.fullmatch(r"[a-f0-9]{12,64}", container):
        raise ValueError("Invalid container identity")
    return invoke(
        [policy["docker"], "inspect", "--format", "{{.Image}}", container], capture=True, timeout=30
    ).strip()


def docker_update(policy, row):
    if not valid_intent(policy, row):
        return "failed", "conflict"
    image = policy["images"].get(row["version"])
    if policy.get("delivery") == "official" and image is None:
        image = official_image(row["version"])
        if image is not None:
            invoke([policy["docker"], "image", "pull", image], timeout=300)
    if image is None:
        return "failed", "version_not_allowed"
    if row["expires"] <= time.time():
        return "failed", "expired"
    label = invoke(
        [
            policy["docker"],
            "image",
            "inspect",
            "--format",
            '{{index .Config.Labels "io.acp-gateway.startup-hold"}}',
            image,
        ],
        capture=True,
        timeout=30,
    ).strip()
    if label != "1":
        return "failed", "unsupported"
    container = _container(policy)
    if not re.fullmatch(r"[a-f0-9]{12,64}", container):
        return "failed", "stale"
    started = _started(policy, container)
    old_image = _running_image(policy, container)
    target_id = invoke(
        [policy["docker"], "image", "inspect", "--format", "{{.Id}}", image],
        capture=True,
        timeout=30,
    ).strip()
    if not all(
        re.fullmatch(r"sha256:[a-f0-9]{64}", v) for v in (old_image, target_id)
    ) or not _standard_mounts(policy, container):
        return "failed", "stale"
    if row["expires"] <= time.time():
        return "failed", "expired"
    root = Path(policy["spool_dir"])
    hold = root / "docker-startup.hold"
    if hold.exists() or hold.is_symlink():
        return "unknown", "unknown"
    reservation_name = "reservation-" + row["id"] + ".json"
    reservation = policy["container_spool"].rstrip("/") + "/" + reservation_name
    try:
        cli(policy, "maintenance", "prepare", "--reservation-file", reservation)
    except (OSError, ValueError, subprocess.SubprocessError):
        try:
            if not _activity(policy)["reserved"]:
                return "failed", "busy"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return "unknown", "unknown"
    backup = Path(policy["work_dir"]) / (row["id"] + ".db")
    try:
        with ExitStack() as cleanup:
            cleanup.callback(_resume_original, policy, reservation)
            if row["expires"] <= time.time():
                return "failed", "expired"
            if _container(policy) != container or _started(policy, container) != started:
                return "failed", "stale"
            backup.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if backup.parent.is_symlink() or Path(policy["database"]).is_symlink():
                raise ValueError("Refusing symlinked update storage")
            backup.touch(mode=0o600, exist_ok=False)
            cleanup.callback(backup.unlink, missing_ok=True)
            pins = image_override(policy, image)
            cleanup.callback(_restore_pins, pins)
            if not _standard_mounts(policy, container, image=image):
                return "failed", "stale"
            with os.fdopen(
                os.open(hold, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                cleanup.callback(hold.unlink, missing_ok=True)
                stream.write(row["id"].encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            if not _activity(policy)["reserved"]:
                raise RecoveryUnknown("Reservation no longer held")
            _require_running(policy, container, started)
            if row["expires"] <= time.time():
                return "failed", "expired"
            cleanup.pop_all()
    except RecoveryUnknown:
        return "unknown", "unknown"
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        return "failed", "failed"

    try:
        result = _replace_container(
            policy, row, container, started, old_image, target_id, hold, backup, pins
        )
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        return "unknown", "unknown"
    try:
        (root / reservation_name).unlink(missing_ok=True)
    except OSError:
        print("Old reservation cleanup failed. Inspect the updater mailbox.", file=sys.stderr)
    return result


def git_update(policy, row):
    # The helper reads the private policy and the already-claimed intent again.
    # No path, branch or shell argument is taken from the remote request.
    if load_policy(policy["policy_file"]) != policy:
        return "failed", "stale"
    result = subprocess.run(  # noqa: S603 — pinned interpreter and local arguments only
        [policy["python"], "-I", "-m", "acp_gateway.git_update", policy["policy_file"], row["id"]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=900,
        check=False,
    )
    if result.returncode == 10:
        return "failed", "version_not_allowed"
    if result.returncode == 11:
        return "failed", "stale"
    if result.returncode == 12:
        return "failed", "expired"
    if result.returncode == 0 and version_info(policy).get("version") == row["version"]:
        return "succeeded", ""
    return "unknown", "unknown"


def execute(policy, row):
    if not valid_intent(policy, row):
        return "failed", "conflict"
    if row["expires"] <= time.time():
        return "failed", "expired"
    if not VERSION.fullmatch(row["version"]):
        return "failed", "version_not_allowed"
    if not VERSION.fullmatch(row["current_version"]) or tuple(
        map(int, row["version"].split("."))
    ) <= tuple(map(int, row["current_version"].split("."))):
        return "failed", "version_not_allowed"
    try:
        info = version_info(policy)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "failed", "stale"
    if info.get("version") != row["current_version"]:
        return "failed", "stale"
    if policy["backend"] == "uv" and (info.get("manager"), info.get("source")) != (
        "uv",
        "registry",
    ):
        return "failed", "unsupported"
    if policy["backend"] == "git" and (info.get("manager"), info.get("source")) != (
        "unmanaged",
        "editable",
    ):
        return "failed", "unsupported"
    if policy["backend"] in {"uv", "git"} and policy["role"] == "connector":
        reason = connector_preflight(policy)
        if reason:
            return "failed", reason
    try:
        if policy["backend"] == "git":
            return git_update(policy, row)
        return uv_update(policy, row) if policy["backend"] == "uv" else docker_update(policy, row)
    except (subprocess.TimeoutExpired, RecoveryUnknown):
        return "unknown", "unknown"
    except (OSError, ValueError, sqlite3.Error):
        if policy["backend"] == "git":
            return "unknown", "unknown"
        if policy["backend"] == "uv":
            result = result_for(policy, row)
            if result:
                return result
            return "unknown", "unknown"
        return "failed", "failed"


def heartbeat(policy, stopped, instance):
    while not stopped.is_set():
        journal = Journal(Path(policy["spool_dir"]) / "operations.db")
        try:
            journal.set_worker(
                {
                    "role": policy["role"],
                    "target": policy["target"],
                    "backend": policy["backend"],
                    "versions": list(policy.get("images", {})),
                    **({"scope": policy["scope"]} if policy["backend"] == "git" else {}),
                    "delivery": policy.get("delivery", "local"),
                    "published": time.time(),
                    "instance": instance,
                }
            )
        finally:
            journal.close()
        stopped.wait(2)


def run(policy, *, policy_path=None):
    root = Path(policy["spool_dir"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or (
        os.name == "posix" and (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077)
    ):
        raise ValueError("Updater spool must be private to the current user")
    with lease(root / "worker.lock", exclusive=True):
        if policy["backend"] == "docker" and not Path(policy["override_file"]).exists():
            # Empty override until the first explicitly allowed immutable image is selected.
            path = Path(policy["override_file"])
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text('{"services":{}}', encoding="utf-8")
            path.chmod(0o600)
        info = version_info(policy)
        if policy["backend"] == "uv" and (info.get("manager"), info.get("source")) != (
            "uv",
            "registry",
        ):
            raise ValueError("Updater requires a registry uv installation")
        if policy["backend"] == "git" and (info.get("manager"), info.get("source")) != (
            "unmanaged",
            "editable",
        ):
            raise ValueError("Git updater requires an editable connector installation")
        journal = Journal(root / "operations.db")
        # A claimed operation is never dispatched again after companion restart.
        for row in journal.unfinished():
            if row["status"] == "running" and OPERATION.fullmatch(row["id"]):
                journal.transition(row["id"], ("running",), "unknown", "unknown")
        stopped = threading.Event()
        instance = uuid4().hex
        handlers = {}
        signalled = [False]

        def request_stop(*_):
            # Signal handlers must not acquire Event's lock: a signal can interrupt wait().
            signalled[0] = True

        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                handlers[signum] = signal.signal(signum, request_stop)
        pulse = threading.Thread(target=heartbeat, args=(policy, stopped, instance), daemon=True)
        pulse.start()
        try:
            while pulse.is_alive() and not signalled[0]:
                request = root / "worker-stop.json"
                if request.exists():
                    value = read_json(request)
                    if value.get("instance") == instance:
                        break
                for row in journal.unfinished():
                    if signalled[0]:
                        break
                    if not valid_intent(policy, row):
                        if row["status"] == "unknown":
                            # A new local policy cannot decide the previous worker's outcome.
                            continue
                        journal.conn.execute(
                            "UPDATE operations SET status='failed',reason='conflict' WHERE id=?",
                            (row["id"],),
                        )
                        continue
                    if row["status"] == "unknown" and policy["backend"] == "uv":
                        result = result_for(policy, row)
                        if result:
                            journal.transition(row["id"], ("unknown",), *result)
                    elif row["status"] == "queued" and journal.transition(
                        row["id"], ("queued",), "running"
                    ):
                        status, reason = execute(policy, row)
                        journal.transition(row["id"], ("running",), status, reason)
                        if status == "succeeded" and policy_path is not None:
                            try:
                                if refresh_after_update(policy, row, policy_path):
                                    return True
                            except (OSError, ValueError, subprocess.SubprocessError):
                                # Outcome is durable; helper delivery must never replay it.
                                print(
                                    "Updater helper refresh failed; inspect local readiness.",
                                    file=sys.stderr,
                                )
                stopped.wait(0.5)
        finally:
            stopped.set()
            pulse.join(timeout=5)
            journal.set_worker({"published": 0})
            journal.close()
            for signum, handler in handlers.items():
                signal.signal(signum, handler)


def refresh_after_update(policy, row, policy_path):
    """Stage the updated helper from the installed package, never from the mailbox."""
    if not policy.get("auto_refresh") or policy_path is None:
        return False
    if not valid_intent(policy, row):
        raise ValueError("Invalid runtime refresh operation")
    arguments = ["updater", "--policy", str(policy_path), "stage-runtime"]
    if policy["backend"] in {"uv", "git"}:
        cli(policy, *arguments)
    else:
        invoke(
            [
                policy["refresh_tool"],
                "tool",
                "run",
                "--python",
                "3.12",
                "--from",
                "acp-gateway==" + row["version"],
                "acpgw",
                *arguments,
            ],
            timeout=300,
        )
    return True


def install_staged_runtime(runtime, spool):
    """Called only after run() releases its worker lease; spool never chooses code."""
    staged = runtime.with_name(runtime.name + ".next")
    with lease(runtime.with_name(runtime.name + ".stage.lock"), exclusive=True):
        if not staged.exists():
            return False
        if (
            staged.is_symlink()
            or runtime.is_symlink()
            or (
                os.name == "posix"
                and (staged.stat().st_uid != os.getuid() or staged.stat().st_mode & 0o077)
            )
        ):
            raise ValueError("Staged runtime must be private")
        files = {
            "worker.py",
            "update_lock.py",
            "update_journal.py",
            "windows_acl.py",
            "update_delivery.py",
        }
        manifest = read_json(staged / "manifest.json").get("files")
        if not isinstance(manifest, dict) or set(manifest) != files:
            raise ValueError("Invalid staged runtime manifest")
        with lease(Path(spool) / "worker.lock", exclusive=True):
            for name in files:
                item = staged / name
                if (
                    item.is_symlink()
                    or item.stat().st_size > 1048576
                    or hashlib.sha256(item.read_bytes()).hexdigest() != manifest[name]
                ):
                    raise ValueError("Staged helper digest mismatch")
            for name in files:
                (staged / name).replace(runtime / name)
            shutil.rmtree(staged)
        return True


def main():
    try:
        policy_path = Path(sys.argv[1]).absolute()
        policy = load_policy(policy_path)
        if run(policy, policy_path=policy_path):
            runtime = Path(__file__).absolute().parent
            if not install_staged_runtime(runtime, policy["spool_dir"]):
                raise ValueError("Updated helper was not staged; service recovery is required")
            os.execv(  # noqa: S606 — verified private helper, same interpreter
                sys.executable, [sys.executable, str(runtime / "worker.py"), str(policy_path)]
            )
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        print(
            "Updater stopped; inspect local policy, installation and operation status.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
