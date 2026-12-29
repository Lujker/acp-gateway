"""Protocol evidence using disposable loopback agents only."""

import asyncio
import hashlib
import json
import socket

import pytest

from acp_gateway.connectors import offline
from fakes.certs import fingerprint, make_cert
from fakes.fake_goose import FakeGooseServer
from fakes.offline import enrolled
from fakes.offline_agent import ALIAS, BACKEND, PIN, settings, setup
from integration.test_hermes_probe import backend as backend


def perform(cfg):
    from acp_gateway.connectors import offline_agent as a

    offline.execute(cfg, "enable")
    key = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    result = a.execute(cfg, "run", task_id=key)
    assert a.execute(cfg, "run", task_id=key) == result
    return result


@pytest.mark.parametrize("trial", ["ok", "wrong-pin", "wrong-secret"])
def test_locked_goose_profile_never_creates_a_session_or_changes_pins(tmp_path, trial):
    cert, key = make_cert(tmp_path)
    with FakeGooseServer(BACKEND, certfile=cert, keyfile=key) as server:
        cfg = setup(
            tmp_path,
            url=server.url("wss"),
            pin=PIN if trial == "wrong-pin" else fingerprint(cert),
            secret="changed" if trial == "wrong-secret" else BACKEND,
        )
        result = perform(cfg)
        assert result["result"] == {
            "endpoint": "reachable" if trial == "ok" else "auth-required",
            "model": "unverified",
        }
        assert server.log == (["initialize"] if trial == "ok" else [])
        assert not server.sessions
        assert not (cfg.settings.resolved_data_dir() / "pins").exists()
        out = json.dumps(result)
        assert all(w not in out for w in (BACKEND, "wss://", "127.0.0.1", fingerprint(cert)))


def test_refused_loopback_is_distinct_from_unknown_provider(tmp_path):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        cfg = setup(tmp_path, url=f"wss://127.0.0.1:{reserve.getsockname()[1]}/acp")
        result = perform(cfg)
        assert result["state"] == "failed"
        assert result["result"] == {"endpoint": "unavailable", "model": "unverified"}


def hermes(tmp_path, endpoint):
    root = tmp_path / "observer"
    root.mkdir(mode=0o700)
    record = {
        "role": endpoint.role,
        "pid": endpoint.pid,
        "protocolVersion": 1,
        "host": endpoint.host,
        "port": endpoint.port,
        "profiles": list(endpoint.profiles),
        "tokenFingerprint": hashlib.sha256(endpoint.token.encode()).hexdigest()[:16],
    }
    for ext, contents in (("json", json.dumps(record)), ("token", endpoint.token)):
        path = root / f"host-{endpoint.role}.{ext}"
        path.touch(mode=0o600)
        path.write_text(contents, encoding="utf-8")
    return settings(
        enrolled(tmp_path),
        agent={
            "alias": ALIAS,
            "kind": "hermes",
            "backend": "hermes",
            "hermes": {"lock_dir": str(root), "role": endpoint.role, "profile": "default"},
            "default_cwd": "/work",
        },
    )


async def test_hermes_ping_only_for_the_local_selected_process(tmp_path, backend):
    endpoint, calls, replies = backend
    cfg = hermes(tmp_path, endpoint)
    result = await asyncio.to_thread(perform, cfg)
    assert result["result"] == {"endpoint": "reachable", "model": "unverified"}
    assert [c["method"] for c in calls] == ["ping"]
    assert not replies and endpoint.token not in json.dumps(result)
    raw = (cfg.settings.resolved_data_dir() / "offline" / "tasks.db").read_bytes()
    assert endpoint.token.encode() not in raw and b"desktop-serve" not in raw


async def test_hermes_profile_and_process_replacement_fenced_before_rpc(tmp_path, backend):
    from acp_gateway.connectors import offline_agent as a

    endpoint, calls, _ = backend
    cfg = hermes(tmp_path, endpoint)
    offline.execute(cfg, "enable")
    key = a.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    file = tmp_path / "observer" / "host-desktop-serve.json"
    original = json.loads(file.read_text(encoding="utf-8"))
    for bad in ({"profiles": ["other"]}, {"pid": endpoint.pid + 1}):
        file.write_text(json.dumps(original | bad), encoding="utf-8")
        with pytest.raises(ValueError):
            await asyncio.to_thread(a.execute, cfg, "run", task_id=key)
    assert not calls


def test_agent_cli_labels_the_endpoint_and_never_promises_a_model(tmp_path, capsys):
    from acp_gateway.cli.main import main

    cert, key = make_cert(tmp_path)
    with FakeGooseServer(BACKEND, certfile=cert, keyfile=key) as server:
        cfg = setup(tmp_path, url=server.url("wss"), pin=fingerprint(cert))
        offline.execute(cfg, "enable")
        args = [
            "--config",
            str(cfg.config_path),
            "--env-file",
            str(cfg.env_file),
            "offline",
            "agent",
        ]
        assert main([*args, "prepare", ALIAS, "--json"]) == 0
        record = json.loads(capsys.readouterr().out)
        assert record["agent"] == ALIAS
        job = record["task_id"]
        assert main([*args, "run", job]) == 0
        out, err = capsys.readouterr()
        assert "reachable" in out and "unverified" in out and not err
        assert BACKEND not in out and "127.0.0.1" not in out
        assert "test-report" not in out and "offline run" not in out
        assert main([*args, "list", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["tasks"][0]["task_id"] == job
        assert main([*args, "prepare", ALIAS, "--ttl", "60"]) == 0
        out = capsys.readouterr().out
        assert "offline agent run" in out
        assert main([*args, "show", job, "--json"]) == 0
        saved = json.loads(capsys.readouterr().out)
        assert saved["result"]["model"] == "unverified"
        assert server.log == ["initialize"]
        assert main([*args, "cancel", job]) == 2
        capsys.readouterr()
        assert main([*args, "prepare", "../invalid"]) == 1
        assert "invalid" not in capsys.readouterr().err

    # The agent is now offline. Both commands read the saved observation.
    for command in (["show", job], ["list"]):
        assert main([*args, *command]) == 0
        text = capsys.readouterr().out
        assert "source clock" in text and "Endpoint was reachable." in text
        assert "unverified" in text and job in text
    assert main([*args, "show", job, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == saved
    assert server.log == ["initialize"]


async def test_missing_hermes_ping_reply_is_unavailable_not_incompatible(
    tmp_path, backend, monkeypatch
):
    from acp_gateway.discovery.hermes_rpc import HermesRpcClient

    endpoint, calls, replies = backend
    cfg = hermes(tmp_path, endpoint)
    original = HermesRpcClient._send

    async def lost_reply(self, frame):
        assert frame["method"] == "ping"
        # Deliberately use a different JSON-RPC response ID. The backend
        # and connection stay healthy while this request times out.
        self.timeout = 0.15
        await original(self, frame | {"id": "other"})

    monkeypatch.setattr(HermesRpcClient, "_send", lost_reply)
    result = await asyncio.to_thread(perform, cfg)
    assert [c["method"] for c in calls] == ["ping"] and not replies
    assert result["result"] == {"endpoint": "unavailable", "model": "unverified"}
