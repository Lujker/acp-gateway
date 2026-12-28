"""The bundle must keep constraints even with non-trivial extraction paths."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX installer")
def test_install_reads_locked_versions_even_with_spaces(tmp_path):
    folder = tmp_path / "My downloads #100% & tools"
    folder.mkdir()
    wheel = folder / "acp_gateway-0.2.8-py3-none-any.whl"
    wheel.touch()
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
printf '%s' "$3" > "$BIN/wheel"
printf '#!/bin/sh\\nprintf "%%s\\\\n" "$@" > "$BIN/setup"\\n' > "$BIN/acpgw"
chmod +x "$BIN/acpgw"
"""
    )
    uv.chmod(0o700)
    config = "config dir"
    result = subprocess.run(
        ["/bin/sh", str(installer), "--config-dir", config],
        cwd=tmp_path,
        env={"PATH": f"{tools}:/usr/bin:/bin", "BIN": str(tools)},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert (tools / "used").read_bytes() == constraints.read_bytes()
    assert (tools / "wheel").read_text() == str(wheel)
    assert (tools / "setup").read_text().splitlines() == ["setup", "--config-dir", config]
