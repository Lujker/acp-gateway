"""The forwarding role is explicit, mutually exclusive with work and negotiated."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.config import Settings
from acp_gateway.connectors import control
from acp_gateway.connectors.protocol import (
    Hello,
    Open,
    ProtocolError,
    Welcome,
    decode_frame,
    encode_frame,
)
from acp_gateway.connectors.relay import RelayPeer

MESH = {"relay_only": True, "listen": {"host": "127.0.0.1"}, "paths": [["work", "mini"]]}


def test_relay_only_needs_listener_without_work():
    assert Settings(connector={"mesh": MESH}).connector.mesh.relay_only
    for other in ({"listen": None}, {"relay_only": "yes"}, {"leaf_id": "work"}):
        with pytest.raises(ValueError):
            Settings(connector={"mesh": MESH | other})
    for key in ("remote_profiles", "result_recovery", "enabled"):
        with pytest.raises(ValueError):
            Settings(connector={"mesh": MESH, key: True})
    with pytest.raises(ValueError):
        Settings(
            connector={"mesh": MESH},
            agents=[{"alias": "a", "url": "ws://127.0.0.1:8765/acp", "default_cwd": "/work"}],
        )


def test_relay_handshake_requires_v2_empty_manifest_and_explicit_role():
    registration = Hello(version=2, computer_id="mini", role="relay", agents=[])
    assert decode_frame(encode_frame(registration)) == registration
    worker = {"alias": "a", "display_name": "A", "kind": "generic", "default_cwd": "/work"}
    for change in ({"version": 1}, {"role": None}, {"agents": [worker]}, {"role": "worker"}):
        with pytest.raises(ValueError):
            Hello.model_validate(registration.model_dump() | change)
    assert "role" not in encode_frame(Welcome(connection_id=uuid4()))


async def test_relay_requires_wss_and_explicit_welcome(monkeypatch):
    hello = Hello(version=2, computer_id="mini", role="relay", agents=[])
    sent = []

    async def send(frame):
        sent.append(decode_frame(frame))

    async def recv():
        return encode_frame(Welcome(connection_id=uuid4()))

    async def close():
        sent.append("closed")

    async def connect(*a, **kw):
        return SimpleNamespace(send=send, recv=recv, close=close, close_code=None)

    monkeypatch.setattr(control, "_NoRedirectConnect", connect)
    for url, options in (
        ("ws://127.0.0.1/connect", {}),
        ("wss://127.0.0.1/connect", {"agent_profiles": True}),
        ("wss://127.0.0.1/connect", {}),
    ):
        with pytest.raises(control.ConnectorAccessError):
            await control.connect_control(url, credential="test", hello=hello, **options)
    assert sent == [hello, "closed"]


async def test_relay_control_rejects_work_even_if_peer_sends_it():
    epoch = uuid4()

    async def frames():
        yield encode_frame(Open(epoch=epoch, stream=uuid4(), alias="echo"))

    async def forbidden(alias):
        pytest.fail("relay dispatched work")

    relay = RelayPeer(frames(), epoch, [], relay_only=True, local_factory=forbidden)
    with pytest.raises(ProtocolError):
        await asyncio.wait_for(relay._read(), 1)
    assert not relay.streams
