"""A local owner can complete and recover one task while totally disconnected."""

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from acp_gateway.cli.main import main
from fakes.offline import SAMPLE, TOKEN, enrolled, report


def test_disconnected_owner_uses_only_the_saved_connector(tmp_path, monkeypatch, capsys):
    cfg = enrolled(tmp_path)

    def denied(*a, **k):
        pytest.fail("unexpected network activity")

    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "bind", denied)
    monkeypatch.setattr(socket.socket, "sendto", denied)

    def cli(*args, code=0):
        argv = ["--config", str(cfg.config_path), "offline", *args, "--json"]
        assert main(argv) == code
        out, err = capsys.readouterr()
        assert TOKEN not in out + err and "acpc_" not in out + err
        if code == 1:
            assert not out and "error" in err
            return
        assert not err
        return json.loads(out)

    assert cli("status")["enabled"] is False
    cli("prepare", code=1)
    assert not (tmp_path / "data" / "offline").exists()
    status = cli("enable", "--ttl", "300")
    assert status["computer"] == "home" and status["enabled"] is True
    assert Path(status["report_path"]) == tmp_path / "data" / "offline" / "test-report.json"
    src = report(tmp_path)
    ticket = cli("prepare", "--ttl", "120")
    assert ticket["state"] == "prepared" and ticket["action"] == "test-report"
    job = ticket["task_id"]
    assert cli("list")["tasks"] == [ticket]
    assert cli("results")["tasks"] == []
    done = cli("run", job)
    assert done["state"] == "succeeded" and done["result"] == SAMPLE
    src.unlink()
    assert cli("run", job) == cli("show", job) == done
    assert cli("results")["tasks"] == [done]
    assert cli("results")["tasks"] == [done]
    assert cli("cancel", job) == done
    other = cli("prepare")["task_id"]
    assert cli("cancel", other)["state"] == "cancelled"
    assert cli("run", other, code=2)["state"] == "cancelled"
    assert cli("disable")["enabled"] is False
    cli("run", job, code=1)
    cli("prepare", code=1)


def test_cli_names_missing_or_unsafe_report_without_echoing_content(tmp_path, capsys):
    cfg = enrolled(tmp_path)
    prefix = ["--config", str(cfg.config_path), "offline"]
    assert main([*prefix, "enable"]) == 0
    assert "test-report.json" in capsys.readouterr().out
    report(tmp_path, b'{"token":"never-print-this"}')
    assert main([*prefix, "prepare", "--json"]) == 0
    job = json.loads(capsys.readouterr().out)["task_id"]
    assert main([*prefix, "run", job]) == 2
    out, err = capsys.readouterr()
    assert "failed" in out and "test-report.json" in out
    assert "never-print-this" not in out + err
    assert main([*prefix, "show", "../../other"]) == 1
    assert "other" not in capsys.readouterr().err


def test_restart_after_commit_cannot_reenter_reader(tmp_path):
    from acp_gateway.connectors.offline import execute

    cfg = enrolled(tmp_path)
    execute(cfg, "enable")
    report(tmp_path)
    task = execute(cfg, "prepare")["task_id"]
    source = Path(__file__).resolve().parents[2] / "src"
    code = """
import sys,os
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from acp_gateway.config import load_config
from acp_gateway.connectors import offline
def stop(*args,**kwargs):
    os._exit(37)
offline.read_report=stop
offline.execute(load_config(Path(sys.argv[2])),"run",task_id=sys.argv[3])
"""
    exited = subprocess.run(
        [sys.executable, "-I", "-c", code, str(source), str(cfg.config_path), task],
        timeout=30,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert exited.returncode == 37, exited.stderr
    for cmd in ("show", "run", "cancel"):
        r = execute(cfg, cmd, task_id=task)
        assert r["state"] == "unknown" and "result" not in r
    assert execute(cfg, "results")["tasks"] == [r]
