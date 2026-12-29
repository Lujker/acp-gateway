"""Build a native executable and versioned archive from the locked environment."""

import json
import os
import platform
import subprocess
import sys
import tarfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from acp_gateway import __version__
from build_release import checksum

ROOT = Path(__file__).resolve().parents[1]


HELPERS = (
    "acp_gateway/adapters/_wsl_runner.py",
    "acp_gateway/connectors/_discovery_probe.py",
    "acp_gateway/connectors/_shell_worker.py",
    "acp_gateway/connectors/_windows_shell_job.py",
)


def build_record(name: str) -> bool:
    """Strip installer-specific records, including local checkout URLs and cache paths."""
    path = PurePosixPath(name.replace("\\", "/"))
    return path.parent.name.endswith(".dist-info") and path.name in {
        "direct_url.json",
        "uv_cache.json",
        "RECORD",
        "INSTALLER",
        "REQUESTED",
    }


def check_entries(entries: Iterable[str]) -> None:
    names = {name.replace("\\", "/") for name in entries}
    if any(map(build_record, names)):
        raise ValueError("Build-host metadata in executable")
    source = ROOT / "src"
    migrations = (source / "acp_gateway/storage/migrations").glob("*.sql")
    required = {path.relative_to(source).as_posix() for path in migrations}
    if not required:
        raise ValueError("Source migrations missing")
    required.update(HELPERS)
    required.update(
        "acp_gateway/webui/" + name for name in ("app.js", "index.html", "mark.svg", "app.css")
    )
    required.add(f"acp_gateway-{__version__}.dist-info/METADATA")
    if missing := sorted(required - names):
        raise ValueError("Executable missing required data: " + ", ".join(missing))


def main() -> None:
    # Only the optional locked build group needs PyInstaller.
    from PyInstaller.archive.readers import CArchiveReader

    if sys.platform not in {"linux", "darwin", "win32"}:
        raise SystemExit("Supported build systems: Linux, macOS, Windows.")
    machine = {"AMD64": "x86_64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())
    if machine not in {"x86_64", "aarch64"}:
        raise SystemExit(f"Unsupported build architecture: {machine}")
    system = {"linux": "linux", "darwin": "macos", "win32": "windows"}[sys.platform]
    executable = "acpgw.exe" if sys.platform == "win32" else "acpgw"
    output = ROOT / "dist" / f"acpgw-{system}-{machine}"
    work = ROOT / "build" / "binary"
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(output),
        "--workpath",
        str(work),
        str(ROOT / "scripts/acpgw.spec"),
    ]
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(work / "cache"))
    subprocess.run(command, cwd=ROOT, env=env, check=True)  # noqa: S603
    check_entries(CArchiveReader(str(output / executable)).toc)
    archive = ROOT / "dist" / f"acpgw-{__version__}-{system}-{machine}.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for path, name in (
            (output / executable, executable),
            (ROOT / "LICENSE", "LICENSE"),
            (ROOT / "docs/setup/binary.md", "INSTALL.md"),
        ):
            bundle.add(path, arcname=name)
    archive.with_suffix(archive.suffix + ".sha256").write_text(
        f"{checksum(archive)}  {archive.name}\n", encoding="utf-8"
    )
    archive.with_suffix(archive.suffix + ".build.json").write_text(
        json.dumps(
            {
                "version": __version__,
                "architecture": machine,
                "system": system,
                "python": platform.python_version(),
                "libc": platform.libc_ver(),
                "lock_sha256": checksum(ROOT / "uv.lock"),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"Executable: {output / executable}")
    print(f"Archive: {archive}")


if __name__ == "__main__":
    main()
