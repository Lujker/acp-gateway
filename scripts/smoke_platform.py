"""Native runner acceptance: uv maintenance, recovery, installer and binary CLI.

Uses explicit temporary config/data and uv tool directories. Does not install
services or contact Telegram or any real agent. Intended for manual CI runners.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import tomllib
import uuid
from pathlib import Path

import yaml

from build_release import export_command
from smoke_mesh import smoke_mesh

REPO = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def set_fixture_version(project: Path, version: str) -> str:
    """Change only the temporary package version and return its previous value."""
    original = project.read_text(encoding="utf-8")
    previous = tomllib.loads(original)["project"]["version"]
    current = f'version = "{previous}"'
    require(current in original, "Missing package version in the smoke fixture")
    project.write_text(original.replace(current, f'version = "{version}"', 1), encoding="utf-8")
    return previous


def maintenance_exit(path: Path, *, deadline: float) -> int:
    """Windows returns after launch. Only the worker can confirm the result."""
    while True:
        record = json.loads(path.read_text(encoding="utf-8"))
        status = record.get("status")
        if status in ("succeeded", "failed"):
            code = record.get("returncode")
            require(
                type(code) is int and code == (0 if status == "succeeded" else 1),
                "Maintenance result and exit code disagree",
            )
            return code
        require(status in ("queued", "running"), "Maintenance result is unknown")
        require(time.monotonic() < deadline, "Maintenance did not finish")
        time.sleep(0.2)


def smoke(wheel: Path, binary: Path | None = None):
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is required")
    with tempfile.TemporaryDirectory(
        prefix="acpgw-native-", ignore_cleanup_errors=os.name == "nt"
    ) as temporary:
        root = Path(temporary)
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("ACPGW_", "AGENT_", "PYTHON", "UV_TOOL"))
        }
        environment.update(
            {
                "UV_TOOL_DIR": str(root / "tools"),
                "UV_TOOL_BIN_DIR": str(root / "bin"),
                "HOME": str(root),
                "USERPROFILE": str(root),
                "LOCALAPPDATA": str(root / "local-app-data"),
                "APPDATA": str(root / "roaming-app-data"),
                "XDG_CONFIG_HOME": str(root / "platform-config"),
                "XDG_DATA_HOME": str(root / "platform-data"),
            }
        )
        if os.name == "nt":
            environment["WIN_PD_OVERRIDE_LOCAL_APPDATA"] = environment["LOCALAPPDATA"]
            environment["WIN_PD_OVERRIDE_APPDATA"] = environment["APPDATA"]
            environment["UV_MANAGED_PYTHON"] = "true"
            environment["UV_PYTHON"] = "3.12"
        if os.name == "nt":
            # This harness runs beside the owner's real connector. Keep every child
            # interpreter's Scheduler lookup in a disposable namespace, including
            # update/recovery workers after a tool environment has been replaced.
            bootstrap = root / "test-bootstrap"
            bootstrap.mkdir()
            task_prefix = "ACP Gateway Smoke-" + uuid.uuid4().hex + "-"
            (bootstrap / "sitecustomize.py").write_text(
                "import sys\nfrom pathlib import Path\n"
                "if Path(sys.executable).resolve().is_relative_to("
                f"Path({str(root / 'tools')!r}).resolve()):\n"
                "    from acp_gateway import windows_service\n"
                "    windows_service.SCRIPT = windows_service.SCRIPT.replace("
                f"'ACP Gateway Connector-', {task_prefix!r})\n",
                encoding="utf-8",
            )
            environment["PYTHONPATH"] = str(bootstrap)
        config_dir = root / "config"
        config = config_dir / "config.yaml"
        env_file = config_dir / ".env"
        entry = root / "bin" / ("acpgw.exe" if os.name == "nt" else "acpgw")
        prefix = [str(entry), "--config", str(config), "--env-file", str(env_file)]

        def run(argv, *, ok=True, cwd=root):
            deadline = time.monotonic() + 240
            result = subprocess.run(  # noqa: S603 — controlled argv
                argv, env=environment, cwd=cwd, capture_output=True, text=True, timeout=240
            )
            if os.name == "nt":
                marker = "ACPGW_MAINTENANCE_RESULT="
                records = [
                    line[len(marker) :]
                    for line in result.stdout.splitlines()
                    if line.startswith(marker)
                ]
                if records:
                    require(len(records) == 1, "Ambiguous Windows maintenance result")
                    result_path = Path(records[0]).resolve(strict=True)
                    require(result_path.is_relative_to(root.resolve()), "Unexpected result path")
                    result.returncode = maintenance_exit(result_path, deadline=deadline)
                elif result.returncode == 0 and argv[: len(prefix)] == prefix:
                    require(
                        argv[len(prefix)] not in ("update", "uninstall"),
                        "Missing Windows maintenance result",
                    )
            if (result.returncode == 0) != ok:
                raise RuntimeError(f"Unexpected exit {result.returncode}: {result.stderr}")
            return result.stdout

        def command(*args, **kwargs):
            return run([*prefix, *args], **kwargs)

        installer = root / "installer"
        installer.mkdir()
        shutil.copy(wheel, installer / wheel.name)
        if os.name == "nt":
            shutil.copy(REPO / "scripts/install_release.ps1", installer / "install.ps1")
            powershell = shutil.which("pwsh") or shutil.which("powershell")
            if powershell is None:
                raise RuntimeError("PowerShell is required for the Windows installer check")
            install_command = [
                powershell,
                "-NoProfile",
                "-File",
                str(installer / "install.ps1"),
                "-ConfigDir",
                str(config_dir),
            ]
        else:
            shutil.copy(REPO / "scripts/install_release.sh", installer / "install.sh")
            install_command = ["sh", str(installer / "install.sh"), "--config-dir", str(config_dir)]

        # Exercise the same lock as the shipped installer. Otherwise the new
        # environment can resolve newer dependencies and compile them again
        # on platforms without a matching upstream wheel.
        constraints = installer / "requirements.lock.txt"
        run(export_command(uv, constraints), cwd=REPO)
        run(
            [
                uv,
                "tool",
                "install",
                "--python",
                "3.12",
                "--constraints",
                constraints.resolve().as_uri(),
                str(wheel.resolve()),
            ]
        )

        def update(package: Path, *, ok=True):
            command("update", "--from", str(package), "--constraints", str(constraints), ok=ok)

        if os.name == "nt":
            run(
                [
                    str(root / "tools/acp-gateway/Scripts/python.exe"),
                    "-c",
                    "import io,colorama; from acp_gateway.log import configure_logging,get_logger; "
                    "s=io.StringIO(); s.isatty=lambda:True; configure_logging(stream=s); "
                    "get_logger('tty-check').info('TTY ready'); assert 'TTY ready' in s.getvalue()",
                ]
            )
        command("setup", "--config-dir", str(config_dir))
        settings = yaml.safe_load(config.read_text(encoding="utf-8"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            settings["gateway"]["port"] = listener.getsockname()[1]
        settings["data_dir"] = str(root / "data")
        config.write_text(yaml.safe_dump(settings), encoding="utf-8")
        secret = env_file.read_bytes()
        command(
            "computers",
            "enroll",
            "native",
            "--name",
            "Native",
            "--token-file",
            str(root / "computer.key"),
        )
        registered = json.loads(command("computers", "list"))
        require(
            json.loads(command("version", "--json"))["manager"] == "uv",
            "native acceptance check failed",
        )

        def start():
            log = (root / "daemon.log").open("wb")
            child = subprocess.Popen(  # noqa: S603 — temporary installed tool
                [*prefix, "serve"], env=environment, cwd=root, stdout=log, stderr=log
            )
            log.close()
            try:
                for _ in range(50):
                    if child.poll() is not None:
                        raise RuntimeError(
                            (root / "daemon.log").read_text(encoding="utf-8", errors="replace")
                        )
                    try:
                        command("status")
                        return child
                    except RuntimeError:
                        time.sleep(0.2)
                raise RuntimeError("Daemon did not become ready")
            except BaseException:
                child.kill()
                child.wait(15)
                raise

        child = start()
        try:
            update(wheel.resolve(), ok=False)
            command("uninstall", ok=False)
            run(install_command, ok=False)
        finally:
            child.terminate()
            child.wait(20)

        fixture = root / "fixture"
        fixture.mkdir()
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copy(REPO / name, fixture / name)
        shutil.copytree(REPO / "src", fixture / "src", ignore=shutil.ignore_patterns("__pycache__"))
        project = fixture / "pyproject.toml"
        version = set_fixture_version(project, "0.1.0+native")
        run([uv, "build", "--wheel", "--out-dir", str(root / "next")], cwd=fixture)
        candidate = next((root / "next").glob("*.whl"))
        update(candidate)
        require(
            json.loads(command("version", "--json"))["version"] == "0.1.0+native",
            "native acceptance check failed",
        )
        require(
            json.loads(command("computers", "list")) == registered, "native acceptance check failed"
        )

        # A package that installs successfully but fails its SQL health probe.
        set_fixture_version(project, "0.1.0+broken")
        migrations = fixture / "src/acp_gateway/storage/migrations"
        next_version = (
            max(int(path.name.split("_", 1)[0]) for path in migrations.glob("[0-9]*.sql")) + 1
        )
        (migrations / f"{next_version:04d}_broken.sql").write_text("INVALID SQL;", encoding="utf-8")
        run([uv, "build", "--wheel", "--out-dir", str(root / "broken")], cwd=fixture)
        update(next((root / "broken").glob("*.whl")), ok=False)
        require(
            json.loads(command("version", "--json"))["version"] == "0.1.0+native",
            "native acceptance check failed",
        )
        require(
            json.loads(command("computers", "list")) == registered, "native acceptance check failed"
        )
        command("update", "--rollback")
        require(
            json.loads(command("version", "--json"))["version"] == version,
            "native acceptance check failed",
        )
        require(
            json.loads(command("computers", "list")) == registered, "native acceptance check failed"
        )
        require(env_file.read_bytes() == secret, "native acceptance check failed")

        run(install_command)
        command("uninstall")
        require(not entry.exists(), "native acceptance check failed")
        require(env_file.read_bytes() == secret, "native acceptance check failed")
        require((root / "data/gateway.db").is_file(), "native acceptance check failed")
        if binary:
            run([str(binary.resolve()), "--version"])
            smoke_mesh(root, lambda *args: run([str(binary.resolve()), *args]))
            run([str(binary.resolve()), "version", "--json"])
            run([str(binary.resolve()), "setup", "--config-dir", str(root / "binary-config")])
            run(
                [
                    str(binary.resolve()),
                    "--config",
                    str(root / "binary-config/config.yaml"),
                    "--env-file",
                    str(root / "binary-config/.env"),
                    "config",
                    "check",
                ]
            )
        print(
            "PASS: native wheel/daemon, active guard, update, failed-health recovery, rollback, "
            "data-preserving uninstall and optional binary/Windows installer."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path, nargs="?")
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--built-binary", action="store_true")
    arguments = parser.parse_args()
    if arguments.wheel_dir:
        wheels = list(arguments.wheel_dir.glob("*.whl"))
        require(len(wheels) == 1, "Expected exactly one wheel")
        arguments.wheel = wheels[0]
    if arguments.wheel is None:
        parser.error("wheel or --wheel-dir is required")
    if arguments.built_binary:
        binaries = [
            path
            for path in (REPO / "dist").glob("acpgw-*/*")
            if path.is_file() and path.name in ("acpgw", "acpgw.exe")
        ]
        require(len(binaries) == 1, "Expected exactly one built executable")
        arguments.binary = binaries[0]
    smoke(arguments.wheel, arguments.binary)
