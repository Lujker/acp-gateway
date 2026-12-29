"""Status from a computer is untrusted metadata. It grants no routing rights."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.protocol import ProtocolError, Welcome, decode_frame, encode_frame
from acp_gateway.connectors.relay import RelayPeer

CONFIG = {"paths": [["work", "mini"]], "peers": {"mini": {"host": "mini.example.org"}}}


def test_health_and_active_path_checks_are_separate_opt_ins():
    plain = MeshSettings(**CONFIG)
    assert not plain.report_health and plain.probe_interval_seconds == 0
    assert MeshSettings(**CONFIG, report_health=True).probe_interval_seconds == 0
    for bad in (1, 59, 3601, True, "120", -1):
        with pytest.raises(ValueError):
            MeshSettings(**CONFIG, probe_interval_seconds=bad)
    assert MeshSettings(**CONFIG, probe_interval_seconds=60).probe_interval_seconds == 60
    assert "mesh_health" not in encode_frame(Welcome(connection_id=uuid4()))


def health(**changes):
    return {
        "certificate": 1980000000,
        "active": 1,
        "capacity": 3,
        "neighbors": [{"node": "mini", "certificate": 1980000000}],
        "probes": [
            {"via": ["mini"], "result": "relay-busy", "hop": 1, "elapsed_ms": 80, "age": 10}
        ],
        **changes,
    }


def packet(**changes):
    return json.dumps(
        {"version": 1, "type": "mesh_health", "epoch": str(uuid4()), "status": health(**changes)}
    )


def test_health_report_limits_untrusted_fields_and_never_accepts_arbitrary_diagnostics():
    report = decode_frame(packet())
    assert decode_frame(encode_frame(report)) == report
    check = health()["probes"][0]
    for fields in (
        {"active": 4},
        {"capacity": 65},
        {"active": True},
        {"error": "private"},
        {"neighbors": health()["neighbors"] * 2},
        {"probes": [check] * 7},
        *(
            {"probes": [check | change]}
            for change in (
                {"via": ["mini", "mini"]},
                {"via": ["a", "b", "c", "d"]},
                {"via": ["host.invalid"]},
                {"age": -1},
                {"elapsed_ms": -1},
                {"hop": 2},
                {"hop": 0},
                {"url": "secret"},
                {"result": "private details"},
                {"result": "auth-required"},
            )
        ),
    ):
        with pytest.raises(ProtocolError):
            decode_frame(packet(**fields))


async def test_health_needs_direction_capability_and_current_epoch():
    report = decode_frame(packet())

    async def frames():
        yield encode_frame(report)

    accepted = []
    for epoch, hook, factory in (
        (uuid4(), accepted.append, None),
        (report.epoch, None, None),
        (report.epoch, accepted.append, object()),
    ):
        relay = RelayPeer(
            frames(), epoch, [], relay_only=True, local_factory=factory, on_mesh_health=hook
        )
        with pytest.raises(ProtocolError):
            await relay._read()
    assert not accepted
    relay = RelayPeer(frames(), report.epoch, [], relay_only=True, on_mesh_health=accepted.append)
    await relay._read()
    assert accepted == [report.status] and not relay.streams


def test_snapshot_uses_ingress_time_not_the_connectors_system_clock():
    from datetime import UTC, datetime, timedelta

    from acp_gateway.connectors.mesh_health import ReceivedHealth

    now = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    saved = ReceivedHealth(decode_frame(packet()).status, now)
    exported = saved.export(now + timedelta(seconds=30), online=True)
    assert not exported["stale"] and exported["reported_at"] == now.isoformat()
    (sample,) = exported["probes"]
    assert sample["checked_at"] == (now - timedelta(seconds=10)).isoformat()
    assert sample["hop"] == 1 and sample["result"] == "relay-busy"
    assert not sample["stale"]
    assert saved.export(now, online=False)["stale"]
    assert saved.export(now + timedelta(seconds=100), online=True)["stale"]
    assert saved.export(now - timedelta(seconds=20), online=True)["stale"]
    old = ReceivedHealth(
        decode_frame(packet(probes=[health()["probes"][0] | {"age": 8000}])).status, now
    )
    assert old.export(now, online=True)["probes"][0]["stale"]


async def test_probe_rotation_excludes_active_path_and_throttles_even_after_reconnect(monkeypatch):
    from acp_gateway.connectors import mesh_health

    clock = [100.0]
    calls = []

    async def measure(mesh, index, pin):
        calls.append(index)
        assert pin is None
        return 401, "auth-required", None

    monkeypatch.setattr(mesh_health, "measure_route", measure)
    monkeypatch.setattr(mesh_health, "monotonic", lambda: clock[0])
    mesh = SimpleNamespace(
        settings=MeshSettings(**CONFIG, probe_interval_seconds=60),
        routes=(("work", "mini"), ("work", "edge")),
        node="work",
    )
    monitor = mesh_health.ProbeHistory()
    assert await monitor.check_one(mesh, 0, None)
    assert not await monitor.check_one(mesh, 0, None)
    clock[0] += 59
    assert not await monitor.check_one(mesh, 1, None)
    clock[0] += 1
    assert await monitor.check_one(mesh, 0, None)
    clock[0] += 60
    assert await monitor.check_one(mesh, 1, None)
    assert calls == [1, 2, 0]
    assert [s.via for s in monitor.samples(mesh)] == [[], ["mini"], ["edge"]]
    assert [s.age for s in monitor.samples(mesh)] == [0, 120, 60]
    mesh.settings = MeshSettings(**CONFIG)
    clock[0] += 240
    assert not await monitor.check_one(mesh, 0, None)


async def test_observation_cannot_fill_the_control_queue():
    from acp_gateway.connectors.mesh_health import publish

    relay = RelayPeer(None, uuid4(), [])
    relay.out_controls = 1
    assert not await asyncio.wait_for(publish(relay, decode_frame(packet()).status), 1)
    assert relay.outbox.empty()
