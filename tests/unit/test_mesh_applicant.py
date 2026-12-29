"""A local leaf name can be chosen before the dispatcher assigns a computer ID."""

import secrets

import pytest

from acp_gateway.cli import wizard
from acp_gateway.config import Settings
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.pairing_client import PairingClient
from fakes.mesh import Identities
from fakes.setup_prompts import Answers


def settings(tmp_path, **optional):
    return Settings(
        data_dir=tmp_path / "work",
        connector={
            "mesh": {
                "paths": [["work", "mini"]],
                "peers": {"mini": {"host": "mini.example.org"}},
                **optional,
            }
        },
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"leaf_id": "wrong"},
        {"leaf_id": "work", "listen": {"host": "127.0.0.1"}},
        {"leaf_id": "work", "paths": [["work", "mini"], ["mini", "work"]]},
    ],
)
def test_leaf_cannot_forward(fields):
    with pytest.raises(ValueError):
        MeshSettings.model_validate({"paths": [["work", "mini"]], **fields})


def test_mesh_launch_never_confuses_a_leaf_with_a_relay(tmp_path):
    cfg = settings(tmp_path, leaf_id="work").connector.mesh
    assert cfg.local_node("pc_new") == "work"
    with pytest.raises(ValueError, match="relay"):
        cfg.local_node("mini")


async def test_mesh_new_request_needs_explicit_leaf(tmp_path):
    Identities(tmp_path, [["work", "mini"]])
    client = PairingClient(tmp_path / "client/pending.json", settings=settings(tmp_path))
    with pytest.raises(ValueError, match="leaf_id"):
        await client.begin("wss://desk.example.org/connect", "owner", "Work")
    with pytest.raises(ValueError):
        await client.begin("wss://desk.example.org/connect", "owner", "Work", target="other")
    assert not client.path.exists()


async def test_mesh_rebind_rejects_mismatched_computer_before_ack(tmp_path):
    Identities(tmp_path, [["work", "mini"]])
    client = PairingClient(tmp_path / "client/pending.json", settings=settings(tmp_path))
    sent = []

    async def rpc(url, payload, *, mesh, allow_ws):
        sent.append(payload["action"])
        assert mesh.node == "work" and not allow_ws
        if payload["action"] == "request":
            return {"request_id": "a" * 32}
        return {
            "computer_id": "changed",
            "credential": "acpc_" + secrets.token_urlsafe(32),
            "status": "issued",
        }

    client.rpc = rpc
    await client.begin("wss://desk.example.org/connect", "owner", "Work", target="work")
    with pytest.raises(ValueError, match="target"):
        await client.finish()
    assert sent == ["request", "claim"]
    assert not list(client.path.parent.glob("*.key"))


def test_mesh_wizard_keeps_trust_and_requires_wss(tmp_path, monkeypatch):
    cfg = settings(tmp_path, leaf_id="work")
    Identities(tmp_path, [["work", "mini"]])
    attempts = []

    async def rpc(url, payload, *, allow_ws, mesh):
        assert mesh.node == "work" and not allow_ws
        attempts.append(payload["action"])
        return {"request_id": "a" * 32, "target": None, "verification": "compare", "expires": 1000}

    monkeypatch.setattr("acp_gateway.connectors.pairing_client.pairing_rpc", rpc)
    path = tmp_path / "client/pending.json"

    def connect(url):
        prompts = Answers(
            **{
                "Server connection URL": url,
                "Dispatcher owner ID": "owner",
                "Owner approved this exact request? Check now": False,
                "I accept unencrypted WS credentials and conversations?": True,
            }
        )
        return wizard._connection(prompts, {}, pairing_path=path, settings=cfg)

    with pytest.raises(ValueError, match="WSS"):
        connect("ws://desk.example.org/connect")
    assert not path.exists()
    with pytest.raises(ValueError, match="Approval pending"):
        connect("wss://desk.example.org/connect")
    assert attempts == ["request"]


@pytest.mark.parametrize("env_only", [True, False])
def test_mesh_wizard_uses_effective_environment_before_any_request(tmp_path, monkeypatch, env_only):
    import json

    import yaml

    from acp_gateway.config import load_config

    config = tmp_path / "config.yaml"
    Identities(tmp_path, [["work", "mini"]])
    mesh = settings(tmp_path, leaf_id="work").connector.mesh.model_dump(mode="json")
    if env_only:
        raw = {}
        monkeypatch.setenv("ACPGW_CONNECTOR__MESH", json.dumps(mesh))
    else:
        raw = {"data_dir": str(tmp_path / "unused"), "connector": {"mesh": mesh}}
        monkeypatch.setenv("ACPGW_CONNECTOR__MESH__PEERS__MINI__HOST", "environment.example.org")
    monkeypatch.setenv("ACPGW_DATA_DIR", str(tmp_path / "work"))
    config.write_text(yaml.safe_dump(raw))
    runtime = load_config(config).settings
    assert runtime.connector.mesh.leaf_id == "work"
    assert runtime.resolved_data_dir() == tmp_path / "work"
    calls = []

    async def rpc(url, payload, *, mesh=None, allow_ws=False):
        if mesh is None:
            pytest.fail("the wizard ignored the configured mesh")
        assert mesh.settings == runtime.connector.mesh
        assert not allow_ws
        calls.append(url)
        return {"request_id": "a" * 32, "target": None, "verification": "compare", "expires": 1000}

    monkeypatch.setattr("acp_gateway.connectors.pairing_client.pairing_rpc", rpc)
    monkeypatch.setattr(wizard, "_managed_running", lambda *a: False)

    def connect(url):
        prompts = Answers(
            **{
                "Server connection URL": url,
                "Dispatcher owner ID": "owner",
                "Owner approved this exact request? Check now": False,
                "I accept unencrypted WS credentials and conversations?": True,
            }
        )
        return wizard.wizard(tmp_path, section="connection", prompts=prompts)

    with pytest.raises(ValueError, match="WSS"):
        connect("ws://desk.example.org/connect")
    with pytest.raises(ValueError, match="WSS"):
        connect("wss://desk.example.org")
    with pytest.raises(ValueError, match="Approval pending"):
        connect("wss://desk.example.org/connect")
    assert calls == ["wss://desk.example.org/connect"]
    assert yaml.safe_load(config.read_text()) == raw


def test_mesh_legacy_file_cannot_save_a_plaintext_target(tmp_path):
    cfg = settings(tmp_path, leaf_id="work")
    prompts = Answers(
        **{
            "Connection method": "advanced credential file",
            "Server connection URL": "ws://desk.example.org/connect",
            "I accept unencrypted WS credentials and conversations?": True,
        }
    )
    with pytest.raises(ValueError, match="WSS"):
        wizard._connection(prompts, {}, settings=cfg)


@pytest.fixture
def relay_settings(tmp_path, monkeypatch):
    import yaml

    from acp_gateway.storage import Store

    config = tmp_path / "config.yaml"
    key = tmp_path / "computer.key"
    store = Store.open_in(tmp_path / "data")
    try:
        store.computers.issue("mini", key, display_name="Mini")
    finally:
        store.close()
    raw = {
        "data_dir": str(tmp_path / "data"),
        "connector": {
            "mesh": {
                "relay_only": True,
                "paths": [["work", "mini"]],
                "listen": {"host": "127.0.0.1"},
            }
        },
    }
    config.write_text(yaml.safe_dump(raw))

    class RelayAnswers(Answers):
        def yes(self, label, default=False):
            assert "manage profiles" not in label
            return label == "Save these settings?"

    answers = RelayAnswers(
        **{
            "Connection method": "advanced credential file",
            "Server connection URL": "wss://desk.example.org/connect",
            "Computer ID registered on the server": "mini",
            "Enrollment key file copied privately from the server": str(key),
        }
    )
    monkeypatch.setattr(wizard, "_managed_running", lambda *a: False)
    monkeypatch.setattr(wizard, "_profiles", lambda *a, **kw: pytest.fail("relay asked for agent"))
    return config, answers


def test_relay_wizard_skips_agent_and_management_prompts(tmp_path, relay_settings, capsys):
    from acp_gateway.config import load_config
    from acp_gateway.connectors.launch import ConnectorLaunch

    config, answers = relay_settings
    assert wizard.wizard(tmp_path, role="connector", prompts=answers) == 0
    cfg = load_config(config)
    launch = ConnectorLaunch.from_saved(cfg)
    assert launch.hello(cfg).role == "relay"
    assert not cfg.settings.agents and not cfg.settings.connector.remote_profiles
    text = capsys.readouterr().out.lower()
    assert "relay only" in text and "acpgw agents" not in text
    with pytest.raises(ValueError, match="relay"):
        wizard.wizard(tmp_path, section="agents", prompts=answers)


@pytest.mark.parametrize("env_only", [False, True])
def test_relay_conflict_detected_before_request(tmp_path, relay_settings, monkeypatch, env_only):
    import json

    import yaml

    config, answers = relay_settings
    profiles = [{"alias": "a", "url": "ws://127.0.0.1:8765/acp", "default_cwd": "/work"}]
    if env_only:
        monkeypatch.setenv("ACPGW_AGENTS", json.dumps(profiles))
    else:
        config.write_text(yaml.safe_dump(yaml.safe_load(config.read_text()) | {"agents": profiles}))
    before = config.read_bytes()
    monkeypatch.setattr(
        wizard, "_connection", lambda *a, **kw: pytest.fail("binding attempted before validation")
    )
    with pytest.raises(ValueError, match="relay_only"):
        wizard.wizard(tmp_path, role="connector", prompts=answers)
    assert config.read_bytes() == before


def test_relay_service_setup_never_provisions_updater(tmp_path, relay_settings, monkeypatch):
    import sys
    from types import SimpleNamespace

    from acp_gateway import service

    _, answers = relay_settings
    starts = []
    monkeypatch.setattr(
        answers,
        "yes",
        lambda label, default=False: label.startswith(("Save these settings", "Install and start")),
    )
    monkeypatch.setattr(
        "acp_gateway.update_bootstrap.ensure_updates",
        lambda *a, **kw: pytest.fail("updater on relay"),
    )
    if sys.platform == "win32":
        monkeypatch.setattr(
            "acp_gateway.windows_service.SetupTask",
            lambda cfg: SimpleNamespace(apply=starts.append),
        )
    elif sys.platform == "linux":
        monkeypatch.setattr(wizard.shutil, "which", lambda name: "systemctl")
        monkeypatch.setattr(service, "unit_path", lambda role: tmp_path / "relay.service")
        monkeypatch.setattr(service, "_systemctl", lambda *a, **kw: "UnitFileState=disabled")
        monkeypatch.setattr(service, "install", lambda cfg, launch: starts.append(launch))
        monkeypatch.setattr(service, "control", lambda *a, **kw: None)
    else:
        pytest.skip("No managed autostart on this system")
    assert wizard.wizard(tmp_path, role="connector", prompts=answers) == 0
    assert len(starts) == 1 and starts[0].computer_id == "mini"


def test_relay_doctor_checks_launch_and_setup_menu(tmp_path, relay_settings, capsys):
    import json

    from acp_gateway.cli.doctor import collect
    from acp_gateway.cli.setup_menu import setup_menu

    config, answers = relay_settings
    assert wizard.wizard(tmp_path, role="connector", prompts=answers) == 0
    checks = {r["name"]: r for r in collect(config)}
    assert checks["agents"]["status"] == "info" and checks["enrollment"]["status"] == "ok"

    class Menu(Answers):
        def choice(self, label, choices, default):
            assert "agents" not in choices and "updater" not in choices
            return "exit"

    capsys.readouterr()
    assert setup_menu(tmp_path, prompts=Menu()) == 0
    text = capsys.readouterr().out.lower()
    assert "relay only" in text and "complete agents" not in text
    state = tmp_path / wizard.STATE
    raw = json.loads(state.read_text())
    raw["connection"]["computer_id"] = "wrong"
    state.write_text(json.dumps(raw))
    assert any(
        r["name"] == "dispatcher"
        and r["status"] == "error"
        and "connector configuration" in r["detail"]
        for r in collect(config)
    )
