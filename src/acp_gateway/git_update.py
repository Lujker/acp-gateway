"""Opt-in, fast-forward updates of the owner's managed editable connector.

Only a private local policy can select a checkout. The request names a stable
version, never a Git ref, command, path or URL. All network Git work precedes
maintenance. The final pull uses the already inspected local commit.
"""

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

from acp_gateway import installation, service_update, service_update_worker
from acp_gateway.config import load_config
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.remote_update_worker import (
    OPERATION,
    VERSION,
    load_policy,
    valid_intent,
    version_info,
)
from acp_gateway.update_journal import Journal

ORIGINS = {
    "https://github.com/Lujker/acp-gateway",
    "https://github.com/Lujker/acp-gateway.git",
    "git@github.com:Lujker/acp-gateway.git",
    "ssh://git@github.com/Lujker/acp-gateway.git",
}


def git(policy, *args, timeout=15):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GCM_INTERACTIVE="never")
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(  # noqa: S603 — local executable and fixed arguments
            [policy["git"], "-C", policy["checkout"], "-c", "submodule.recurse=false", *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if result.returncode or output.tell() > 262144:
            raise ValueError("Git check or fast-forward failed")
        output.seek(0)
        return output.read().decode("utf-8").rstrip("\r\n")


def inspect_checkout(policy):
    root = Path(policy["checkout"])
    metadata = root / ".git"
    if (
        root.resolve(strict=True) != root
        or not metadata.is_dir()
        or metadata.resolve() != metadata
        or any(
            (metadata / name).exists()
            for name in (
                "MERGE_HEAD",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
                "rebase-apply",
                "rebase-merge",
                "sequencer",
                "index.lock",
                "BISECT_LOG",
            )
        )
        or policy["origin"] not in ORIGINS
        or git(policy, "remote", "get-url", "--all", "origin") != policy["origin"]
    ):
        raise ValueError("Requires a clean main checkout tracking the approved origin/main")
    # Ask Git for the branch, tip, upstream and local edits in one snapshot.
    status = git(
        policy,
        "status",
        "--porcelain=v2",
        "--branch",
        "--no-ahead-behind",
        "--untracked-files=normal",
        "--ignore-submodules=none",
    )
    headers = {}
    for line in status.splitlines():
        if not line.startswith("# "):
            raise ValueError("Local files have changed")
        name, _, value = line[2:].partition(" ")
        headers[name] = value
    if (
        headers.get("branch.head") != "main"
        or headers.get("branch.upstream") != "origin/main"
        or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", headers.get("branch.oid", ""))
    ):
        raise ValueError("Expected main tracking origin/main")
    return headers["branch.oid"]


def check_installation(root):
    venv = root / ".venv"
    if (
        venv.resolve() != venv
        or venv != Path(sys.prefix).resolve()
        or Path(__file__).resolve() != root / "src/acp_gateway/git_update.py"
    ):
        raise ValueError("Run this command from the selected editable checkout's own .venv")


def policy_fields(checkout):
    root = checkout.expanduser().resolve(strict=True)
    check_installation(root)
    executable = shutil.which("git")
    if not executable:
        raise ValueError("Git is unavailable")
    entry = Path(sys.executable).with_name("acpgw.exe" if sys.platform == "win32" else "acpgw")
    if not entry.is_file():
        raise ValueError("Missing acpgw entry point in checkout .venv")
    fields = {
        "backend": "git",
        "checkout": str(root),
        "git": str(Path(executable).absolute()),
        "python": sys.executable,
        "entry": str(entry),
        "uv": installation._uv(),
    }
    fields["origin"] = git(fields, "remote", "get-url", "--all", "origin")
    inspect_checkout(fields)
    return fields


def project(policy, commit):
    data = tomllib.loads(git(policy, "show", commit + ":pyproject.toml"))
    metadata = data["project"]
    if metadata["name"] != installation.PACKAGE:
        raise ValueError("Wrong release project")
    return metadata, data.get("build-system")


def prepare_release(policy, row):
    version = row["version"]
    if not VERSION.fullmatch(version) or len(version) > 64:
        raise ValueError("An exact stable version is required")
    old = inspect_checkout(policy)
    ref = "refs/tags/v" + version
    git(
        policy,
        "fetch",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-write-fetch-head",
        "origin",
        ref + ":" + ref,
        timeout=90,
    )
    new = git(policy, "rev-parse", "--verify", ref + "^{commit}")
    git(policy, "merge-base", "--is-ancestor", old, new)
    current, build = project(policy, old)
    target, target_build = project(policy, new)
    if (
        current["version"] != row["current_version"]
        or target["version"] != version
        or build != target_build
        or any(
            current.get(key) != target.get(key)
            for key in ("requires-python", "dependencies", "optional-dependencies", "scripts")
        )
    ):
        raise ValueError("Version mismatch or dependency changes require a local update")
    # Git normally overwrites ignored files when a new release starts tracking
    # their paths. Do not lose a local .env, config or any such directory.
    added = git(policy, "diff", "--no-renames", "--name-only", "--diff-filter=A", "-z", old, new)
    prepared = old, new, added.split("\0")[:-1]
    check_ready(policy, prepared)
    return prepared


def check_ready(policy, prepared):
    old, _, additions = prepared
    if inspect_checkout(policy) != old:
        raise ValueError("Checkout moved during update")
    root = Path(policy["checkout"])
    for filename in additions:
        item = root / filename
        if item.resolve() != item or item.exists():
            raise ValueError("A local path conflicts with the release")


def pull_release(policy, prepared):
    check_ready(policy, prepared)
    _, commit, _ = prepared
    git(
        policy,
        "pull",
        "--ff-only",
        "--no-rebase",
        "--no-autostash",
        "--no-recurse-submodules",
        "--no-tags",
        ".",
        commit,
        timeout=60,
    )
    if inspect_checkout(policy) != commit:
        raise ValueError("Checkout did not reach the pinned release")


def install_metadata(policy, *, preview=None):
    """Refresh only this editable package. Never resolve a new dependency set."""
    destination = ["--target", str(preview)] if preview else ["--python", policy["python"]]
    result = subprocess.run(  # noqa: S603 — local uv and checkout pinned by the owner
        [
            policy["uv"],
            "--offline",
            "--no-config",
            "pip",
            "install",
            *destination,
            "--no-deps",
            "--editable",
            policy["checkout"],
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise ValueError("Offline editable metadata refresh failed")


def preview_release(policy, commit):
    """Check the selected tag's actual packaging inputs before reserving a service."""
    with tempfile.TemporaryDirectory(prefix="acpgw-editable-") as directory:
        root = Path(directory)
        archive, source = root / "release.tar", root / "source"
        git(policy, "archive", "--format=tar", "--output", str(archive), commit, timeout=60)
        with tarfile.open(archive, "r:") as tar:
            if any(not (entry.isfile() or entry.isdir()) for entry in tar):
                raise ValueError("Non-regular paths in Git release")
            tar.extractall(source, filter="data")
        install_metadata({**policy, "checkout": str(source)}, preview=root / "preview")


def validate_selection(policy):
    check_installation(Path(policy["checkout"]))
    if Path(sys.executable) != Path(policy["python"]):
        raise ValueError("Unexpected interpreter")
    cfg = load_config(Path(policy["config"]), Path(policy["env_file"]))
    spool = cfg.settings.updates.spool_dir or cfg.settings.resolved_data_dir() / "update-spool"
    if (
        not cfg.settings.updates.enabled
        or ConnectorLaunch.from_saved(cfg).computer_id != policy["target"]
        or spool.resolve() != Path(policy["spool_dir"]).resolve()
    ):
        raise ValueError("Connector update selection changed")


def apply(policy, row):
    """Revalidate before touching the service, then use the existing idle fence."""
    if (
        not valid_intent(policy, row)
        or row["status"] != "running"
        or tuple(map(int, row["version"].split(".")))
        <= tuple(map(int, row["current_version"].split(".")))
    ):
        return 11
    if not 0 < row["expires"] - time.time() <= 300:
        return 12
    validate_selection(policy)
    try:
        prepared = prepare_release(policy, row)
        preview_release(policy, prepared[1])
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.SubprocessError):
        return 10

    def replace():
        with installation.runtime_lease(exclusive=True):
            if time.time() >= row["expires"]:
                raise ValueError("Expired checkout update")
            validate_selection(policy)
            pull_release(policy, prepared)
            install_metadata(policy)
            info = version_info(policy)
            if (info.get("manager"), info.get("source"), info.get("version")) != (
                "unmanaged",
                "editable",
                row["version"],
            ):
                raise ValueError("Unverified editable metadata")

    with installation._service_update_guard(SimpleNamespace()):
        validate_selection(policy)
        service = service_update.inspect_service(policy["config"], policy["env_file"], "connector")
        if not service["running"] or service["role"] != "connector":
            return 11
        service_update.preflight_activity(service)
        check_ready(policy, prepared)
        if time.time() >= row["expires"]:
            return 12
        root = Path(policy["spool_dir"])
        plan = {
            "python": policy["python"],
            "entry": policy["entry"],
            "operation_id": row["id"],
            "reservation": str(root / (row["id"] + ".git-reservation.json")),
            "result": str(root / (row["id"] + ".git-result.json")),
        }
        if sys.platform == "win32":
            from acp_gateway import windows_service

            plan["windows_script"] = windows_service.SCRIPT
        # A helper restart must never repeat an attempt, including a failed stop.
        if Path(plan["result"]).exists():
            return 1
        try:
            service_update_worker.record(plan, "running", "inspect")
            service_update_worker.run_service_update(plan, service, replace=replace)
            service_update_worker.record(plan, "succeeded", "complete", 0)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            with contextlib.suppress(OSError, ValueError):
                service_update_worker.record(plan, "unknown", plan.get("_phase", "inspect"), 1)
            return 1
    return 0


def main(policy_file, key):
    if not OPERATION.fullmatch(key):
        return 11
    policy = load_policy(policy_file)
    if policy["backend"] != "git":
        return 11
    journal = Journal(Path(policy["spool_dir"]) / "operations.db")
    try:
        row = journal.get(key)
    finally:
        journal.close()
    try:
        return apply(policy, row)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        # Only explicit preflight returns can prove that no change occurred.
        return 1


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
