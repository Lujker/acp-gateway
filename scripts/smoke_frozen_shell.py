"""Run the built shell helpers with fixed, model-free commands in a disposable directory."""

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acp_gateway import __version__
from acp_gateway.config import AgentProfile
from acp_gateway.connectors import shell_runner


def require(result, state, code=None, output=""):
    if (
        result["state"] != state
        or not result["cleanup_verified"]
        or result["exit_code"] != code
        or result["output"] != output
        or result["output_omitted"]
    ):
        # Never log unexpected command output, which could contain environment data.
        raise RuntimeError(
            f"Expected {state}, got {result['state']}, reason={result['reason']!r}, "
            f"exit={result['exit_code']}, cleanup verified={result['cleanup_verified']}"
        )


async def exercise(binary, cwd):
    windows = sys.platform == "win32"
    profile = AgentProfile(
        alias="example",
        kind="codex",
        backend="codex",
        default_cwd=str(cwd),
        codex={"mode": "work"},
    )
    runner = shell_runner.ShellRunner(profile)
    if windows:
        success = (
            "if ($env:ACPGW_SMOKE_PRIVATE) { exit 9 }; "
            "[Console]::Write([IO.File]::ReadAllText((Join-Path (Get-Location) 'input.txt')))"
        )
        failure = "[Console]::Error.Write('failed'); exit 7"
        wait = (
            "[Console]::Write('partial'); "
            "[IO.File]::WriteAllText((Join-Path (Get-Location) 'started'), 'ok'); "
            "Start-Sleep -Seconds 30"
        )
    else:
        success = 'test -z "$ACPGW_SMOKE_PRIVATE" || exit 9; cat input.txt'
        failure = "printf failed >&2; exit 7"
        wait = "printf partial; printf ok > started; sleep 30"
    (cwd / "input.txt").write_text("OK · 雪", encoding="utf-8")
    # Use the source-side client with the executable path and mode it would
    # see inside the bundle. Supervisor, worker, pipes and cleanup are real.
    target = SimpleNamespace(executable=str(binary), platform=sys.platform, frozen=True)
    with ExitStack() as context:
        context.enter_context(patch.object(shell_runner, "sys", target))
        context.enter_context(patch.dict("os.environ", {"ACPGW_SMOKE_PRIVATE": "sentinel"}))
        if windows:
            from acp_gateway.connectors import windows_shell

            context.enter_context(patch.object(windows_shell, "sys", target))
        require(await runner.run(success, str(cwd), timeout=45), "completed", 0, "OK · 雪")
        print("PASS: isolated working directory, filtered environment and Unicode", flush=True)
        require(await runner.run(failure, str(cwd), timeout=45), "failed", 7, "\n[stderr]\nfailed")
        print("PASS: nonzero exit code and stderr", flush=True)
        cancel = asyncio.Event()
        pending = asyncio.create_task(runner.run(wait, str(cwd), timeout=55, cancel=cancel))
        try:
            async with asyncio.timeout(45):
                while not (cwd / "started").is_file():
                    if pending.done():
                        raise RuntimeError("The frozen command did not start")
                    await asyncio.sleep(0.05)
        finally:
            cancel.set()
            result = await pending
        require(result, "cancelled")
        print("PASS: cancellation, no partial output and verified cleanup", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Local acpgw executable from build_binary.py")
    args = parser.parse_args()
    if sys.platform not in {"linux", "win32"}:
        parser.error("The managed shell requires Windows or Linux")
    binary = args.binary.resolve(strict=True)
    if not binary.is_file() or binary.name != ("acpgw.exe" if sys.platform == "win32" else "acpgw"):
        parser.error("Expected the native acpgw executable")
    with tempfile.TemporaryDirectory(prefix="acpgw frozen ") as root:
        version = subprocess.run(  # noqa: S603 - explicit local build under test
            [str(binary), "version", "--json"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=45,
        )
        expected = {"version": __version__, "manager": "binary", "source": "file"}
        if json.loads(version.stdout) != expected:
            raise RuntimeError("Unexpected binary installation metadata")
        print("PASS: standalone version and installation source", flush=True)
        asyncio.run(exercise(binary, Path(root)))


if __name__ == "__main__":
    main()
