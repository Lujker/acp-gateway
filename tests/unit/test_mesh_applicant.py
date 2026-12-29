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
