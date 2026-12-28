"""A terminal error after starting the worker must not undo the handoff."""

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from acp_gateway import installation, service_update
from acp_gateway.cli.main import _build_parser


def test_cli_exits_cleanly_after_reader_closes_pipe():
    # A buffered stdout may flush a second time at interpreter shutdown (exit 120).
    import os

    reader, writer = os.pipe()
    os.close(reader)
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from acp_gateway.installation import _report_queued; "
                "_report_queued('Use update --status', 'result.json')",
            ],
            stdin=subprocess.DEVNULL,
            stdout=writer,
            stderr=subprocess.PIPE,
            timeout=30,
        )
    finally:
        os.close(writer)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("managed", [False, True])
@pytest.mark.parametrize("mode", ["utf8", "legacy", "broken", "spawn_error"])
def test_worker_owns_handoff_after_spawn(tmp_path, monkeypatch, managed, mode):
    home = tmp_path / "Данные 日本"
    home.mkdir()
    temporary = home / "working"
    temporary.mkdir()
    for name in ("acpgw.exe", "acpgw"):
        (home / name).touch()

    def probe(argv, **kwargs):
        if argv[1:4] == ["tool", "dir", "--bin"]:
            content = str(home)
        else:
            assert argv[1] == "-c"
            content = json.dumps({"config": None, "database": None, "env_file": None})
        return subprocess.CompletedProcess(argv, 0, stdout=content)

    class Output(io.StringIO):
        @property
        def encoding(self):
            return "cp1252" if mode == "legacy" else "utf-8"

        def write(self, text):
            if mode == "broken" and started:
                raise BrokenPipeError
            text.encode(self.encoding)
            return super().write(text)

    def launch(argv, **kwargs):
        if mode == "spawn_error":
            raise OSError("worker could not start")
        assert kwargs["stdout"] == kwargs["stderr"] == kwargs["stdin"] == subprocess.DEVNULL
        started.append(Path(argv[-1]))

    started = []
    output = Output()
    fake_sys = SimpleNamespace(
        platform="win32",
        stdout=output,
        stderr=sys.stderr,
        executable=sys.executable,
        _base_executable=sys.executable,
        prefix=str(home),
    )
    monkeypatch.setattr(installation, "sys", fake_sys)
    monkeypatch.setattr(installation.paths, "data_dir", lambda: home)
    monkeypatch.setattr(installation, "lease_path", lambda: home / "tool.lock")
    monkeypatch.setattr(installation, "_uv", lambda: "uv")
    monkeypatch.setattr(installation, "tempfile", SimpleNamespace(mkdtemp=lambda **kw: temporary))
    monkeypatch.setattr(
        installation,
        "subprocess",
        SimpleNamespace(run=probe, Popen=launch, DEVNULL=subprocess.DEVNULL),
    )
    monkeypatch.setattr(service_update, "resolve_selection", lambda *a: (None, None, "connector"))
    monkeypatch.setattr(service_update, "inspect_service", lambda *a: {})
    monkeypatch.setattr(service_update, "preflight_activity", lambda *a, **kw: None)
    args = _build_parser().parse_args(["update", "--from", "fixture.whl"])
    route = home / "updates/tool"
    pointer = route / ("service-operation.json" if managed else "last-operation.json")

    def handoff():
        if managed:
            installation._handoff_service_update(args, 7)
        else:
            installation._handoff(args, ["uv", "tool", "install"], 7)

    with contextlib.redirect_stdout(output):
        if mode == "spawn_error":
            with pytest.raises(OSError, match="could not start"):
                handoff()
        else:
            handoff()
    if mode == "spawn_error":
        assert not started and not temporary.exists()
        assert not managed or not pointer.exists()
        [result] = route.glob("*result.json")
        assert json.loads(result.read_text(encoding="utf-8"))["status"] == "failed"
        return
    assert started == [temporary / "plan.json"]
    plan = json.loads(started[0].read_text(encoding="utf-8"))
    assert json.loads(pointer.read_text(encoding="utf-8"))["result"] == plan["result"]
    assert json.loads(Path(plan["result"]).read_text(encoding="utf-8"))["status"] == "queued"
    if mode == "utf8":
        assert "ACPGW_MAINTENANCE_RESULT=" + plan["result"] in output.getvalue().splitlines()
    elif mode == "legacy":
        assert "update --status" in output.getvalue()
        assert "ACPGW_MAINTENANCE_RESULT=" not in output.getvalue()
