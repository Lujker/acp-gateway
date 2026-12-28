"""Exercise the platform smoke fixtures without installing or starting anything."""

import subprocess
import sys
import tomllib
from pathlib import Path


def test_native_upgrade_fixtures_preserve_utf8_metadata(tmp_path):
    project = tmp_path / "pyproject.toml"
    original = {"version": "0.3.0", "description": "Русский · 日本語"}
    project.write_text(
        '[project]\nversion = "0.3.0"\ndescription = "Русский · 日本語"\n', encoding="utf-8"
    )
    # Fail on implicit locale reads and writes even on a UTF-8 test host.
    subprocess.run(
        [
            sys.executable,
            "-X",
            "warn_default_encoding",
            "-W",
            "error::EncodingWarning",
            "-c",
            "import sys; from pathlib import Path; from smoke_platform import set_fixture_version;"
            "p = Path(sys.argv[1]); "
            "assert set_fixture_version(p, '0.1.0+native') == '0.3.0'; "
            "assert set_fixture_version(p, '0.1.0+broken') == '0.1.0+native'",
            str(project),
        ],
        cwd=Path(__file__).resolve().parents[2] / "scripts",
        check=True,
        timeout=15,
    )
    result = tomllib.loads(project.read_text(encoding="utf-8"))
    assert result["project"] == {**original, "version": "0.1.0+broken"}
