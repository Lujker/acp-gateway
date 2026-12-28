import json
import os
import sys

import httpx
import pytest

from acp_gateway import installation
from acp_gateway.cli.main import main


@pytest.fixture
def uv_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {"version": "0.1.0", "manager": "uv", "source": "file"},
    )
    monkeypatch.setattr(installation, "_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(installation.paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(installation, "_service_preflight", lambda **kwargs: [])
    return tmp_path


def test_binary_reports_its_own_source_without_inspecting_build_machine(monkeypatch, capsys):
    monkeypatch.setattr(installation.sys, "frozen", True, raising=False)
    monkeypatch.setattr(installation.shutil, "which", lambda *_: pytest.fail("looked up uv"))
    monkeypatch.setattr(installation, "_source", lambda: pytest.fail("read build metadata"))
    assert main(["version", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "version": installation.__version__,
        "manager": "binary",
        "source": "file",
    }


def test_version_without_configuration(monkeypatch, capsys):
    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {"version": "0.1.0", "manager": "unmanaged", "source": "editable"},
    )
    assert main(["--config", "/missing/config.yaml", "version", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "editable"


@pytest.mark.parametrize(
    "status,code", [("queued", 2), ("running", 2), ("failed", 1), ("succeeded", 0)]
)
def test_maintenance_status_reports_durable_result(uv_tool, capsys, status, code):
    directory = installation.paths.data_dir() / "updates" / installation.lease_path().stem
    directory.mkdir(parents=True)
    result = directory / "job.result.json"
    result.write_text(json.dumps({"status": status, "returncode": None if code == 2 else code}))
    (directory / "last-operation.json").write_text(json.dumps({"result": str(result)}))
    assert main(["update", "--status"]) == code
    assert json.loads(capsys.readouterr().out)["status"] == status


def test_maintenance_status_refuses_pointer_outside_installation(uv_tool, capsys):
    directory = installation.paths.data_dir() / "updates" / installation.lease_path().stem
    directory.mkdir(parents=True)
    (directory / "last-operation.json").write_text(json.dumps({"result": str(uv_tool / "other")}))
    assert main(["update", "--status"]) == 1
    assert "invalid maintenance result pointer" in capsys.readouterr().err


@pytest.mark.parametrize("manager", ["unmanaged", "binary"])
def test_other_installations_are_not_modified(monkeypatch, capsys, manager):
    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {"version": "0.1.0", "manager": manager, "source": "file"},
    )
    monkeypatch.setattr(os, "execv", lambda *args: pytest.fail("unexpected mutation"))
    assert main(["uninstall"]) == 1
    assert "original package manager" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "linux", reason="Linux runtime lease")
def test_active_runtime_blocks_mutation(uv_tool, monkeypatch, capsys):
    monkeypatch.setattr(os, "execv", lambda *args: pytest.fail("active runtime modified"))
    with installation.runtime_lease():
        # Different descriptors in one process also conflict on Linux flock.
        assert main(["update", "--version", "0.2.0"]) == 1
        assert main(["uninstall"]) == 1
    assert "installation is in use" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "linux", reason="Linux runtime lease")
def test_update_uses_named_requirement_and_holds_lease(uv_tool, monkeypatch):
    calls = []

    def execute(args, argv, descriptor):
        calls.append(argv)
        with pytest.raises(ValueError, match="in use"), installation.runtime_lease():
            pass

    monkeypatch.setattr(installation, "_handoff", execute)
    assert main(["update", "--from", "https://example.com/acp_gateway-0.2.0-py3-none-any.whl"]) == 0
    assert calls == [
        [
            "/usr/bin/uv",
            "tool",
            "install",
            "--force",
            "--python",
            "3.12",
            "acp-gateway @ https://example.com/acp_gateway-0.2.0-py3-none-any.whl",
            "--refresh-package",
            "acp-gateway",
        ]
    ]


def test_file_install_needs_explicit_source(uv_tool, monkeypatch, capsys):
    monkeypatch.setattr(os, "execv", lambda *args: pytest.fail("unexpected mutation"))
    assert main(["update"]) == 1
    assert "require update --from" in capsys.readouterr().err


@pytest.mark.parametrize("source", ["--help", "other-package", "https://example.com/\nsecret"])
def test_invalid_sources_are_rejected(uv_tool, capsys, source):
    assert main(["update", f"--from={source}"]) == 1


def test_dry_run_does_not_remove_units(uv_tool, monkeypatch):
    monkeypatch.setattr(
        installation, "_service_preflight", lambda **kwargs: pytest.fail("mutation")
    )
    assert main(["uninstall", "--dry-run"]) == 0


@pytest.mark.skipif(os.name == "nt", reason="systemd preflight is Linux-only")
def test_services_are_all_preflighted_before_uninstall(monkeypatch, tmp_path):
    from acp_gateway import service

    for role, marker in (("gateway", service.MARKER), ("connector", service.CONNECTOR_MARKER)):
        (tmp_path / role).write_text(
            marker + "ExecStart=" + service._quote(installation.sys.executable) + " serve\n"
        )
    monkeypatch.setattr(service, "unit_path", lambda role: tmp_path / role)
    monkeypatch.setattr(
        service,
        "_systemctl",
        lambda *args: "active" if service.CONNECTOR_UNIT in args else "inactive",
    )
    monkeypatch.setattr(
        service, "control", lambda *args, **kwargs: pytest.fail("partial uninstall")
    )
    with pytest.raises(ValueError, match="--role connector stop"):
        installation._service_preflight(uninstall=True)


@pytest.mark.parametrize("foreign", [False, True])
def test_update_check_ignores_yanked_and_prerelease(monkeypatch, capsys, foreign):
    data = {
        "info": {
            "project_urls": {
                "Repository": "https://example.com/foreign" if foreign else installation.REPOSITORY
            }
        },
        "releases": {"0.1.0": [{}], "0.2.0": [{}], "9.0.0": [{"yanked": True}], "10.0.0a1": [{}]},
    }

    def get(client, url):
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "get", get)
    if foreign:
        with pytest.raises(ValueError, match="does not identify"):
            installation.check_update()
    else:
        assert installation.check_update() == 0
        assert "latest stable PyPI release: 0.2.0" in capsys.readouterr().out


def test_manager_checks_current_environment_not_just_uv_on_path(monkeypatch, tmp_path):
    monkeypatch.setattr(installation.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(installation, "_tool_directory", lambda executable: tmp_path)
    monkeypatch.setattr(installation, "_source", lambda: "file")
    monkeypatch.setattr(installation.sys, "prefix", str(tmp_path / "another-environment"))
    assert installation.installation_info()["manager"] == "unmanaged"
    monkeypatch.setattr(installation.sys, "prefix", str(tmp_path / "acp-gateway"))
    assert installation.installation_info()["manager"] == "uv"


@pytest.mark.parametrize("latest", [None, "0.1.0", "0.2.0"])
def test_stable_update_never_downgrades_or_stops_services(uv_tool, monkeypatch, capsys, latest):
    from packaging.version import Version

    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {
            "version": "0.2.0rc5" if latest != "0.2.0" else "0.2.0",
            "manager": "uv",
            "source": "registry",
        },
    )
    monkeypatch.setattr(
        installation, "latest_stable_release", lambda: Version(latest) if latest else None
    )
    monkeypatch.setattr(installation, "_uv", lambda: pytest.fail("no update needed"))
    assert main(["update", "--stable", "--with-services"]) == 0
    assert "services are unchanged" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "linux", reason="Linux runtime lease")
@pytest.mark.parametrize("managed", [False, True])
def test_stable_update_resolves_exact_version_before_handoff(uv_tool, monkeypatch, managed):
    from packaging.version import Version

    monkeypatch.setattr(
        installation,
        "installation_info",
        lambda: {
            "version": "0.2.0rc5",
            "manager": "uv",
            "source": "registry",
        },
    )
    monkeypatch.setattr(installation, "latest_stable_release", lambda: Version("0.2.0"))
    calls = []
    if managed:
        monkeypatch.setattr(
            installation, "_handoff_service_update", lambda args, fd: calls.append(args.version)
        )
    else:
        monkeypatch.setattr(
            installation, "_handoff", lambda args, command, fd: calls.append(command)
        )
    assert main(["update", "--stable", *(["--with-services"] if managed else [])]) == 0
    if managed:
        assert calls == ["0.2.0"]
    else:
        assert "acp-gateway==0.2.0" in calls[0]


def test_stable_update_refuses_file_install_and_conflicting_selector(uv_tool, monkeypatch, capsys):
    monkeypatch.setattr(installation, "latest_stable_release", lambda: pytest.fail("wrong channel"))
    assert main(["update", "--stable"]) == 1
    assert "registry installation" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["update", "--stable", "--version", "0.2.0"])


def test_update_passes_the_complete_lock_path_to_uv(uv_tool, monkeypatch):
    folder = uv_tool / "User name #100% & data"
    folder.mkdir()
    lock = folder / "requirements.lock.txt"
    lock.write_text("example==1.0\n")
    wheel = folder / "acp_gateway-0.2.8-py3-none-any.whl"
    wheel.touch()
    calls = []
    monkeypatch.setattr(installation, "_handoff", lambda args, argv, fd: calls.append(argv))
    assert main(["update", "--from", str(wheel), "--constraints", str(lock)]) == 0
    [argv] = calls
    assert "acp-gateway @ " + wheel.resolve().as_uri() in argv
    assert argv[argv.index("--constraints") + 1] == lock.resolve().as_uri()


@pytest.mark.parametrize(
    ("offline", "source", "refresh"),
    [
        ("1", "path", False),
        ("true", "uri", False),
        ("0", "path", True),
        (None, "path", True),
        ("1", "https", True),
    ],
)
def test_offline_local_wheel_avoids_refresh_conflict(
    uv_tool, monkeypatch, offline, source, refresh
):
    if offline is None:
        monkeypatch.delenv("UV_OFFLINE", raising=False)
    else:
        monkeypatch.setenv("UV_OFFLINE", offline)
    wheel = uv_tool / "acp_gateway-0.3.0-py3-none-any.whl"
    wheel.touch()
    uri = wheel.resolve().as_uri()
    if source == "https":
        uri = "https://example.com/" + wheel.name
    calls = []
    monkeypatch.setattr(installation, "_handoff", lambda args, argv, fd: calls.append(argv))
    assert main(["update", "--from", str(wheel) if source == "path" else uri]) == 0
    [argv] = calls
    assert "--force" in argv and f"acp-gateway @ {uri}" in argv
    assert ("--refresh-package" in argv) == refresh


def test_local_wheel_in_hash_directory_is_staged_with_the_worker(tmp_path):
    folder = tmp_path / "Данные %20 #1"
    folder.mkdir()
    original = folder / "acp_gateway-0.3.0-py3-none-any.whl"
    original.write_bytes(b"wheel bytes")
    lock = folder / "requirements.lock.txt"
    worker = tmp_path / "maintenance"
    worker.mkdir()
    argv = [
        "uv",
        "tool",
        "install",
        "acp-gateway @ " + original.as_uri(),
        "--constraints",
        lock.as_uri(),
    ]
    prepared = installation._stage_local_wheel(str(original), argv, worker)
    local = worker / original.name
    assert prepared == [*argv[:3], "acp-gateway @ " + local.as_uri(), *argv[4:]]
    assert original.read_bytes() == local.read_bytes() == b"wheel bytes"
    assert argv[3] == "acp-gateway @ " + original.as_uri()


@pytest.mark.parametrize(
    "source",
    [
        None,
        "https://example.com/acp_gateway-0.3.0-py3-none-any.whl#part",
        "git+file:///repo#x",
        "package %23/a.whl",
    ],
)
def test_staging_ignores_nonlocal_and_unambiguous_sources(tmp_path, source):
    argv = ["uv", "tool", "install", "acp-gateway @ file:///elsewhere.whl"]
    assert installation._stage_local_wheel(source, argv, tmp_path) == argv
    assert not list(tmp_path.glob("*.whl"))


def test_uv_tool_directory_uses_utf8_with_a_legacy_console(monkeypatch, tmp_path):
    import subprocess

    directory = tmp_path / "Мои программы"

    def run(argv, **kwargs):
        assert argv == ["uv", "tool", "dir"]
        output = str(directory).encode("utf-8").decode(kwargs.get("encoding", "cp866"))
        return subprocess.CompletedProcess(argv, 0, output + "\r\n", "")

    monkeypatch.setattr(installation.subprocess, "run", run)
    assert installation._tool_directory("uv") == directory.resolve()
