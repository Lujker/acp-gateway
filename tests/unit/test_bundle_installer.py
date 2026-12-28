"""The bundle must keep constraints even with non-trivial extraction paths."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX installer")
@pytest.mark.parametrize("folder_name", ["My downloads & tools", "Поставка %20 #1 & 100%", "A; B"])
@pytest.mark.parametrize("fail", [False, True])
def test_install_keeps_the_local_wheel_and_constraints(tmp_path, folder_name, fail):
    folder = tmp_path / folder_name
    folder.mkdir()
    wheel = folder / "acp_gateway-0.2.8-py3-none-any.whl"
    wheel.write_bytes(b"selected release")
    constraints = folder / "requirements.lock.txt"
    constraints.write_bytes(b"dependency==1.0\n")
    installer = folder / "install.sh"
    shutil.copyfile(SCRIPTS / "install_release.sh", installer)
    tools = tmp_path / "uv bin"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text(
        """#!/bin/sh
set -eu
if [ "$2" = "dir" ]; then
    printf '%s\\n' "$BIN"
    exit 0
fi
[ "$2" = "install" ]
while [ "$#" -gt 0 ] && [ "$1" != "--constraints" ]; do shift; done
[ "$#" -eq 3 ]
# Before uv 0.13 even a quoted --constraints argument is split on spaces.
case "$2" in
    -) cat > "$BIN/used" ;;
    *' '*) exit 42 ;;
    *) cat "$2" > "$BIN/used" ;;
esac
case "$3" in
    *'#'*|*';'*) exit 43 ;;
esac
cat "$3" > "$BIN/wheel"
printf '%s' "$3" > "$BIN/path"
if [ "$FAIL" = "yes" ]; then exit 13; fi
printf '#!/bin/sh\\nprintf "%%s\\\\n" "$@" > "$BIN/setup"\\n' > "$BIN/acpgw"
chmod +x "$BIN/acpgw"
"""
    )
    uv.chmod(0o700)
    config = "config dir"
    result = subprocess.run(
        ["/bin/sh", str(installer), "--config-dir", config],
        cwd=tmp_path,
        env={
            "PATH": f"{tools}:/usr/bin:/bin",
            "BIN": str(tools),
            "TMPDIR": str(tmp_path),
            "FAIL": "yes" if fail else "no",
        },
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == (13 if fail else 0), result.stderr
    assert (tools / "used").read_bytes() == constraints.read_bytes()
    assert (tools / "wheel").read_bytes() == wheel.read_bytes() == b"selected release"
    passed = Path((tools / "path").read_text())
    assert passed.name == wheel.name
    if passed != wheel:
        assert passed.is_relative_to(tmp_path)
        assert not passed.parent.exists()
    if fail:
        assert not (tools / "setup").exists()
        return
    assert (tools / "setup").read_text().splitlines() == ["setup", "--config-dir", config]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell installer")
def test_windows_install_preserves_local_uri_and_stops_before_setup(tmp_path):
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not ps:
        pytest.skip("PowerShell unavailable")
    folder = tmp_path / "Поставка %20 #1 & 100%"
    folder.mkdir()
    wheel = folder / "acp_gateway-0.2.8-py3-none-any.whl"
    wheel.touch()
    lock = folder / "requirements.lock.txt"
    lock.touch()
    installer = folder / "install.ps1"
    shutil.copyfile(SCRIPTS / "install_release.ps1", installer)
    tools = tmp_path / "test tools"
    tools.mkdir()
    (tools / "uv.ps1").write_text(
        """if ($args[1] -eq 'dir') {
    Write-Output $env:TEST_BIN
    exit 0
}
if ($args[1] -ne 'install') { exit 12 }
[IO.File]::WriteAllLines((Join-Path $env:TEST_BIN 'args.txt'), [string[]]$args)
exit 13
""",
        encoding="ascii",
    )
    result = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-File", str(installer)],
        cwd=tmp_path,
        env={**os.environ, "PATH": str(tools), "TEST_BIN": str(tools)},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert b"exit 13" in result.stderr, result.stderr
    argv = (tools / "args.txt").read_text(encoding="utf-8-sig").splitlines()
    assert argv[:4] == ["tool", "install", "--python", "3.12"]
    assert argv[4].startswith("acp-gateway @ file:///")
    assert argv[5] == "--constraints"
    for uri, file in [(argv[4].removeprefix("acp-gateway @ "), wheel), (argv[6], lock)]:
        assert " " not in uri and "#" not in uri
        assert Path(url2pathname(urlsplit(uri).path)) == file
    assert not (tools / "acpgw.exe").exists()
