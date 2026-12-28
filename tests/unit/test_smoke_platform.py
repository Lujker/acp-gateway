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


def test_platform_first_install_and_installer_use_the_release_lock(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest

    import smoke_platform

    wheel = tmp_path / "acp_gateway-0.3.0-py3-none-any.whl"
    wheel.write_bytes(b"fixture")
    lock = None

    class InstallChecked(Exception):
        pass

    def inspect(argv, *, cwd, env, **kwargs):
        nonlocal lock
        if argv[1] == "export":
            assert cwd == smoke_platform.REPO
            assert {"--frozen", "--no-dev", "--no-emit-project"} <= set(argv)
            lock = Path(argv[argv.index("--output-file") + 1])
            lock.write_text("example==1.0", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        assert argv[1:3] == ["tool", "install"]
        installer = Path(env["UV_TOOL_DIR"]).parent / "installer"
        assert lock == installer / "requirements.lock.txt"
        assert argv[argv.index("--constraints") + 1] == lock.resolve().as_uri()
        assert (installer / wheel.name).read_bytes() == b"fixture"
        raise InstallChecked

    monkeypatch.setattr(smoke_platform, "subprocess", SimpleNamespace(run=inspect))
    monkeypatch.setattr(smoke_platform.shutil, "which", lambda name: name)
    with pytest.raises(InstallChecked):
        smoke_platform.smoke(wheel)
