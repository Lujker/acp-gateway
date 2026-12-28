"""Local companion policy provisioning, without starting a worker or uv maintenance."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from test_saved_connector_launch import saved as saved

from acp_gateway import installation, update_runner
from acp_gateway.cli.main import main


@pytest.fixture
def provision(saved, tmp_path, monkeypatch):
    config, _ = saved
    env = tmp_path / "private.env"
    env.write_text("")
    bin_dir = tmp_path / "Мои программы"
    bin_dir.mkdir()
    calls = []

    def run(command, **kw):
        calls.append(command)
        output = str(bin_dir).encode("utf-8").decode(kw.get("encoding", "cp866"))
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(
        installation, "installation_info", lambda: {"manager": "uv", "source": "registry"}
    )
    monkeypatch.setattr(installation, "_uv", lambda: "/fake/uv")
    monkeypatch.setattr(installation, "lease_path", lambda: tmp_path / "installation.lock")
    monkeypatch.setattr(installation.paths, "data_dir", lambda: tmp_path / "platform-data")
    # Keep Windows ACL and discovery subprocesses real. Only mock the uv lookup.
    monkeypatch.setattr(update_runner, "subprocess", SimpleNamespace(run=run))
    return config, env, calls


def test_init_policy_records_exact_paths_and_no_secrets_or_start(provision, tmp_path):
    config, env, calls = provision
    policy = tmp_path / "updater.json"
    assert (
        main(
            [
                "--config",
                str(config),
                "--env-file",
                str(env),
                "updater",
                "--policy",
                str(policy),
                "--init",
                "--role",
                "connector",
            ]
        )
        == 0
    )
    value = json.loads(policy.read_text())
    assert value["auto_refresh"] is True
    assert value["target"] == "home" and value["role"] == "connector"
    assert value["config"] == str(config) and value["env_file"] == str(env)
    assert value["result_dir"] == str(tmp_path / "platform-data/updates/installation")
    binary = "acpgw.exe" if update_runner.sys.platform == "win32" else "acpgw"
    assert value["entry"] == str(tmp_path / "Мои программы" / binary)
    assert "acpc_" not in policy.read_text()
    assert calls == [["/fake/uv", "tool", "dir", "--bin"]]
    original = policy.read_bytes()
    with pytest.raises(FileExistsError):
        update_runner.init_policy(policy, config, env, role="connector")
    assert policy.read_bytes() == original


def test_non_registry_installation_cannot_provision_native_updater(
    provision, tmp_path, monkeypatch
):
    config, env, calls = provision
    monkeypatch.setattr(
        installation, "installation_info", lambda: {"manager": "unmanaged", "source": "editable"}
    )
    policy = tmp_path / "updater.json"
    with pytest.raises(ValueError, match="registry"):
        update_runner.init_policy(policy, config, env, role="connector")
    assert not policy.exists() and not calls
