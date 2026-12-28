"""Opt-in Windows->WSL tests with synthetic peers; never real model calls."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from acp_gateway.agents.client import AgentClient
from acp_gateway.config import AgentProfile

DISTRIBUTION = os.environ.get("ACPGW_TEST_WSL_DISTRIBUTION")
USER = os.environ.get("ACPGW_TEST_WSL_USER")
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not DISTRIBUTION or not USER,
    reason="explicit Windows WSL synthetic test opt-in required",
)


def run_linux(*argv):
    launcher = Path(os.environ["SYSTEMROOT"]) / "System32" / "wsl.exe"
    return subprocess.run(
        [str(launcher), "--distribution", DISTRIBUTION, "--user", USER, "--exec", *argv],
        capture_output=True,
        timeout=15,
    )


def linux_path(path):
    value = path.as_posix()
    assert len(path.drive) == 2 and path.drive[1] == ":"
    return "/mnt/" + path.drive[0].lower() + "/" + value[3:]


def create_client(tmp_path, kind, scenario):
    source = (
        Path(__file__).parents[1]
        / "fakes"
        / ("codex_peer.py" if kind == "codex" else "claude_code_peer.py")
    )
    script = tmp_path / "synthetic-peer"
    body = source.read_text().replace('SCENARIO = "happy"', f"SCENARIO = {scenario!r}")
    if kind == "claude_code":
        # Native request IDs are unique across turns, unlike the single-turn fixture.
        body = body.replace('"permission-1"', '("permission-" + str(len(history)))')
    header = (
        "#!/usr/bin/python3\nimport json,os; from pathlib import Path; "
        "Path('native-owned.json').write_text(json.dumps({'pid':os.getpid(),"
        "'start':Path('/proc/self/stat').read_text().split()[21]}))\n"
    )
    script.write_bytes((header + body).encode("utf-8"))
    cwd = linux_path(tmp_path)
    executable = linux_path(script)
    assert (
        run_linux(
            "/usr/bin/python3", "-c", "import os,sys;os.chmod(sys.argv[1],0o700)", executable
        ).returncode
        == 0
    )
    (tmp_path / "wsl-home").mkdir()
    (tmp_path / "agent-profile").mkdir()
    profile = AgentProfile(
        alias="synthetic",
        kind=kind,
        backend=kind,
        default_cwd=cwd,
        **{
            kind: {
                "executable": executable,
                "request_timeout": 10,
                "turn_timeout": 15,
                "wsl": {
                    "distribution": DISTRIBUTION,
                    "user": USER,
                    "home": cwd + "/wsl-home",
                    "agent_home": cwd + "/agent-profile",
                },
            }
        },
    )
    return AgentClient(profile, pin_dir=tmp_path / "pins", reconnect_delays=())


def owned_not_running(tmp_path):
    marker = tmp_path / "native-owned.json"
    if not marker.exists():
        return True
    identity = json.loads(marker.read_text())
    code = (
        "from pathlib import Path;import sys;p=Path('/proc')/sys.argv[1]/'stat';"
        "d=p.read_text().split() if p.exists() else [];"
        "sys.exit(0 if not d or d[21]!=sys.argv[2] or d[2]=='Z' else 1)"
    )
    return (
        run_linux(
            "/usr/bin/python3", "-c", code, str(identity["pid"]), identity["start"]
        ).returncode
        == 0
    )


@pytest.mark.parametrize("kind", ["codex", "claude_code"])
@pytest.mark.parametrize("allow", [False, True])
async def test_windows_wsl_two_turns_stream_and_once_only_decisions(tmp_path, kind, allow):
    client = create_client(tmp_path, kind, "approval" if kind == "codex" else "permission-Bash")
    seen = []

    async def choose(request):
        seen.append(request)
        return request.option("allow_once" if allow else "reject_once").option_id

    client.set_permission_handler(choose)
    stream = None
    try:
        sid = await client.new_session()
        stream = client._transport
        first = await client.ask(sid, "hello")
        second = await client.ask(sid, "hello")
        assert first.text == ("Hello world" if kind == "codex" else "hello")
        assert second.text == ("Hello world" if kind == "codex" else "hello|hello")
        assert len(seen) == 2
    finally:
        await client.close()
    assert stream.process.returncode == 0 and stream.uncertain == 0
    assert stream.process._wsl_cleanup_verified is True
    assert owned_not_running(tmp_path)
    if kind == "codex":
        rows = [
            json.loads(line) for line in (tmp_path / "synthetic-peer.log").read_text().splitlines()
        ]
        decisions = [
            row["result"]["decision"]
            for row in rows
            if row.get("id") == "approval-1" and "method" not in row
        ]
        assert decisions == ["accept" if allow else "decline"] * 2
    else:
        rows = [
            json.loads(line)["frame"]
            for line in (tmp_path / "claude-peer.log").read_text().splitlines()
        ]
        decisions = [
            row["response"]["response"]["behavior"]
            for row in rows
            if row.get("type") == "control_response"
        ]
        assert decisions == ["allow" if allow else "deny"] * 2


@pytest.mark.parametrize("kind", ["codex", "claude_code"])
async def test_windows_wrapper_loss_preserves_uncertainty_without_native_fallback(tmp_path, kind):
    client = create_client(tmp_path, kind, "happy")
    try:
        await client.connect()
        stream = client._transport
        stream.process.terminate()  # only this test's owned Windows launcher
        await asyncio.wait_for(stream.closed.wait(), 10)
    finally:
        await client.close()
    assert stream.uncertain >= 1
    assert stream.process.returncode is not None
    # Native children should stop; never equate this to native-turn cancellation.
    assert owned_not_running(tmp_path)


def shell_profile(tmp_path):
    from acp_gateway.connectors.shell_runner import ShellRunner

    directory = tmp_path / "work with spaces"
    (directory / "home").mkdir(parents=True)
    cwd = linux_path(directory)
    profile = AgentProfile(
        alias="synthetic",
        kind="codex",
        backend="codex",
        default_cwd=cwd,
        codex={
            "mode": "work",
            "executable": "/bin/false",
            "wsl": {"distribution": DISTRIBUTION, "user": USER, "home": cwd + "/home"},
        },
    )
    return ShellRunner(profile), directory, cwd


async def test_windows_wsl_shell_preserves_unicode_cwd_and_stderr(tmp_path, monkeypatch):
    shell, directory, cwd = shell_profile(tmp_path)
    monkeypatch.setenv("ACPGW_SMOKE_PRIVATE", "sentinel")
    (directory / "value").write_text("OK · 雪", encoding="utf-8")
    assert shell.interpreter == "bash (WSL)"
    result = await shell.run(
        'test -z "$ACPGW_SMOKE_PRIVATE" && test "$HOME" = "$PWD/home" || exit 9; '
        "cat value; printf failed >&2; exit 7",
        cwd,
    )
    assert result["state"] == "failed" and result["exit_code"] == 7
    assert result["cleanup_verified"] and not result["output_omitted"]
    assert result["output"] == "OK · 雪\n[stderr]\nfailed"


async def test_windows_wsl_shell_cancel_after_start_cleans_up_without_partial_output(tmp_path):
    shell, directory, cwd = shell_profile(tmp_path)
    cancelled = asyncio.Event()
    operation = asyncio.create_task(
        shell.run("printf partial; printf ready > started; sleep 30", cwd, cancel=cancelled)
    )
    try:
        async with asyncio.timeout(15):
            while not (directory / "started").is_file():
                if operation.done():
                    pytest.fail("WSL shell finished before reporting startup")
                await asyncio.sleep(0.05)
    finally:
        cancelled.set()
        result = await asyncio.wait_for(operation, timeout=15)
    assert result["state"] == "cancelled" and result["cleanup_verified"]
    assert not result["output"] and result["exit_code"] is None


def process_manager(tmp_path, local):
    from acp_gateway.adapters.claude_code import ClaudeCodeProcessManager
    from acp_gateway.adapters.codex import CodexProcessManager
    from acp_gateway.config import AppConfig, SecretStore, Settings
    from acp_gateway.connectors.launch import local_policies

    profile = local.profile
    kind = profile.kind
    settings = getattr(profile, kind)
    config = AppConfig(Settings(agents=[profile], data_dir=tmp_path), SecretStore(), None, None)
    manager_type = CodexProcessManager if kind == "codex" else ClaudeCodeProcessManager
    manager = manager_type(
        settings, local_policies(config)[profile.alias], sessions=local.managed_sessions()
    )
    return config, manager


@pytest.mark.parametrize("kind", ["codex", "claude_code"])
async def test_windows_wsl_idle_waits_for_approval_then_releases_and_resumes(tmp_path, kind):
    """Use real Windows launchers and Linux children, with a one-second test timer."""
    from acp_gateway.adapters.runtime_inventory import connector_inventory, watch_idle
    from acp_gateway.connectors.protocol import RuntimeSessionRef

    scenario = "approval" if kind == "codex" else "permission-Bash"
    local = create_client(tmp_path, kind, scenario)
    profile = local.profile
    getattr(profile, kind).idle_timeout = 1
    _, manager = process_manager(tmp_path, local)
    managers = {profile.alias: manager}
    client = AgentClient(profile, pin_dir=tmp_path / "pins", transport_factory=manager.open)
    deciding = asyncio.Event()
    release = asyncio.Event()
    decisions = []

    async def choose(request):
        deciding.set()
        await release.wait()
        decisions.append(request)
        return request.option("reject_once").option_id

    client.set_permission_handler(choose)
    prompt = watcher = None
    try:
        sid = await client.new_session()
        refs = [RuntimeSessionRef(alias=profile.alias, session_id=sid)]

        def snapshot():
            return connector_inventory([profile], managers, 1, refs)

        prompt = asyncio.create_task(client.ask(sid, "hello"))
        await asyncio.wait_for(deciding.wait(), timeout=12)
        stream = next(iter(manager._streams))
        watcher = asyncio.create_task(watch_idle(managers, interval=0.05))
        # Wait past a real deadline with a permission pending. Polling the
        # inventory must not prevent the next idle shutdown.
        await asyncio.sleep(1.2)
        busy = snapshot()
        assert busy.matched == [0] and sid not in busy.model_dump_json()
        row = busy.profiles[0]
        assert row.environment == "wsl" and row.launchers == row.approvals == row.turns == 1
        assert row.idle_timeout == 1 and not row.closing
        release.set()
        assert (await prompt).text == ("Hello world" if kind == "codex" else "hello")
        async with asyncio.timeout(12):
            while snapshot().profiles[0].launchers or manager._streams:
                await asyncio.sleep(0.05)
        empty = snapshot()
        assert empty.matched == [] and not empty.profiles[0].uncertain
        assert stream.process._wsl_cleanup_verified and owned_not_running(tmp_path)
        assert (await client.ask(sid, "hello")).text == (
            "Hello world" if kind == "codex" else "hello|hello"
        )
        assert len(decisions) == 2 and snapshot().matched == [0]
    finally:
        release.set()
        for task in (watcher, prompt):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await client.close()
        await manager.close()
    assert owned_not_running(tmp_path)


@pytest.mark.parametrize("kind", ["codex", "claude_code"])
async def test_windows_wsl_diagnostics_only_explicitly_initialize_and_release(tmp_path, kind):
    from types import SimpleNamespace
    from uuid import uuid4

    from acp_gateway.connectors.computer_diagnostics import ComputerDiagnostics
    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.protocol import InstallationReport, RuntimeRequest

    local = create_client(tmp_path, kind, "happy")
    config, manager = process_manager(tmp_path, local)
    profile = local.profile
    maintenance = ConnectorMaintenance([profile], {profile.alias: manager})
    report = InstallationReport(
        platform="win32", manager="unmanaged", source="editable", installed_version="0.2.8"
    )
    updates = SimpleNamespace(
        report=lambda: report,
        readiness=lambda backend: "worker_stopped" if backend == "git" else "unknown",
    )
    processes = []

    async def factory(alias, diagnostic_failure=None):
        assert alias == profile.alias
        if kind == "claude_code":
            connection = await manager.open(on_failed_cleanup=diagnostic_failure)
        else:
            connection = await manager.open()
        processes.append(connection.process)
        return connection

    diagnostics = ComputerDiagnostics(config, maintenance, updates, {profile.alias: local}, factory)
    maintenance.services.append(diagnostics)
    try:
        summary = await diagnostics.request(
            RuntimeRequest(epoch=uuid4(), request=uuid4(), action="diagnostics")
        )
        assert summary.diagnostics.probe == "not_run"
        assert summary.diagnostics.updater == "worker_stopped"
        assert not processes and not (tmp_path / "native-owned.json").exists()
        checked = await diagnostics.request(
            RuntimeRequest(epoch=uuid4(), request=uuid4(), action="initialize", alias=profile.alias)
        )
        assert checked.diagnostics.probe == "ok" and checked.diagnostics.maintenance == "idle"
        assert checked.diagnostics.probe_alias == profile.alias
        assert len(processes) == 1 and processes[0]._wsl_cleanup_verified
        assert processes[0].returncode is not None and owned_not_running(tmp_path)
        assert not manager.runtime_inventory()["transports"]
        if kind == "codex":
            log = (tmp_path / "synthetic-peer.log").read_text().splitlines()
            methods = [json.loads(line).get("method") for line in log]
            assert "initialize" in methods
            assert not {"thread/start", "thread/resume", "turn/start"}.intersection(methods)
        else:
            log = (tmp_path / "claude-peer.log").read_text().splitlines()
            frames = [json.loads(line)["frame"] for line in log]
            assert "argv" in frames[0]
            assert [r["type"] for r in frames[1:]] == ["control_request"]
            assert frames[1]["request"]["subtype"] == "initialize"
    finally:
        await manager.close()
