"""Fencing, resource limits and cancellation around the control writer."""

import asyncio
import json
import threading
from uuid import uuid4

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.maintenance import ConnectorMaintenance
from acp_gateway.connectors.protocol import OfflineAck, OfflineReport, ProtocolError, encode_frame
from acp_gateway.connectors.relay import RelayPeer
from fakes.offline import TOKEN, enrolled


def active_lifetime():
    t = offline_clock.tick()
    return offline_clock.Window(t, t + 60 * offline_clock.NS)


def message(epoch):
    return OfflineReport(
        epoch=epoch,
        request=uuid4(),
        until=1_798_000_100,
        report={
            "task_id": uuid4().hex,
            "state": "cancelled",
            "action": "test-report",
            "created_at": 1_798_000_000,
            "expires_at": 1_798_000_100,
            "updated_at": 1_798_000_005,
        },
    )


def response(frame):
    return OfflineAck(
        epoch=frame.epoch, request=frame.request, task_id=frame.report.task_id, status="stored"
    )


async def incoming(*frames):
    for frame in frames:
        yield encode_frame(frame)


async def test_unnegotiated_wrong_direction_old_epoch_and_relay_closed():
    epoch = uuid4()
    called = []

    def record(frame):
        called.append(frame)
        return "stored"

    for frame, options in (
        (message(epoch), {}),
        (response(message(epoch)), {}),
        (response(message(epoch)), dict(on_offline_report=record)),
        (message(epoch), dict(offline_uploader=object())),
        (message(epoch), dict(on_offline_report=record, relay_only=True)),
        (message(uuid4()), dict(on_offline_report=record)),
        (response(message(uuid4())), dict(offline_uploader=object())),
    ):
        relay = RelayPeer(incoming(frame), epoch, ["work"], **options)
        with pytest.raises(ProtocolError):
            await relay._read()
    assert not called


async def test_burst_never_reaches_disk_or_uses_more_than_one_reply_per_frame(monkeypatch):
    epoch = uuid4()
    first = message(epoch)
    second = message(epoch)
    writes, sent = [], []

    def record(frame):
        writes.append(frame)
        return "stored"

    async def ack(frame):
        sent.append(frame)

    relay = RelayPeer(incoming(first, second), epoch, ["work"], on_offline_report=record)
    monkeypatch.setattr(relay, "send", ack)
    await relay._read()
    assert writes == [first]
    assert sent == [response(first), response(second).model_copy(update={"status": "retry"})]


@pytest.fixture
def ready(tmp_path):
    from acp_gateway.connectors.offline_upload import OfflinePublisher

    cfg = enrolled(tmp_path)
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw["connector"] = {"publish_offline_results": True}
    cfg.config_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(cfg.config_path)
    launch = ConnectorLaunch.from_saved(cfg)
    service = ConnectorMaintenance([], {})
    publisher = OfflinePublisher(cfg, launch, TOKEN, service)
    service.services.append(publisher)
    args = (launch.hello(cfg), launch.dispatcher_url, TOKEN, launch.tls_fingerprint)
    return publisher, service, args


def test_binding_cannot_move_to_other_registration_url_pin_or_credential(ready):
    publisher, _, args = ready
    for i, bad in enumerate(
        (
            args[0].model_copy(update={"computer_id": "mini"}),
            "wss://other.example.org/connect",
            "acpc_" + "A" * 43,
            "b" * 64,
        )
    ):
        changed = list(args)
        changed[i] = bad
        with pytest.raises(ProtocolError):
            publisher.bind(*changed)
    assert publisher.bind(*args) is not None


@pytest.mark.parametrize("stops", [1, 3])
async def test_drain_cancellation_waits_for_worker_and_fences_unsent_frames(
    ready, monkeypatch, stops
):
    from acp_gateway.connectors import offline_upload

    publisher, service, args = ready
    session = publisher.bind(*args)
    relay = RelayPeer(None, uuid4(), ["test"], offline_uploader=session)
    started, release = threading.Event(), threading.Event()

    def blocking(cfg, owner, epoch, stopping, *, submit):
        started.set()
        assert release.wait(10)
        submit(message(epoch), active_lifetime())

    monkeypatch.setattr(offline_upload, "claim", blocking)
    token = service.apply("prepare")["token"]
    assert not await session.poll(relay)
    assert not started.is_set()
    service.apply("resume", token)
    task = asyncio.create_task(session.poll(relay))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        with pytest.raises(ValueError, match="busy"):
            service.apply("prepare")
        states = []
        for _ in range(stops):
            task.cancel()
            await asyncio.sleep(0.01)
            states.append((task.done(), service.status()["pending_requests"]))
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert states == [(False, 1)] * stops
    assert service.status()["idle_observed"] and relay.outbox.empty()


async def test_ack_only_for_current_queued_packet_and_no_write_after_closure(ready, monkeypatch):
    from acp_gateway.connectors import offline_upload

    publisher, service, args = ready
    session = publisher.bind(*args)
    relay = RelayPeer(None, uuid4(), ["test"], offline_uploader=session)
    frame = message(relay.epoch)
    good = response(frame)
    acked = []

    def choose(cfg, owner, epoch, stopping, *, submit):
        submit(frame, active_lifetime())
        return frame

    def mark(cfg, owner, ack):
        acked.append(ack)
        return True

    monkeypatch.setattr(offline_upload, "claim", choose)
    monkeypatch.setattr(offline_upload, "acknowledge", mark)
    monkeypatch.setattr("acp_gateway.connectors.offline.now", lambda: frame.until - 1)
    task = asyncio.create_task(session.poll(relay))
    try:
        payload, _, _, done, _ = await asyncio.wait_for(relay.outbox.get(), 5)
        assert payload == encode_frame(frame)
        done.set_result(None)
        for key, bad in (("epoch", uuid4()), ("request", uuid4()), ("task_id", "d" * 32)):
            session.receive(good.model_copy(update={key: bad}))
        await asyncio.sleep(0)
        assert not task.done() and not acked
        session.receive(good)
        session.receive(good.model_copy(update={"status": "conflict"}))
        assert await task
        assert acked == [good]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    relay.invalidate()
    assert not await session.poll(relay)
    assert relay.outbox.empty() and service.status()["idle_observed"]


async def test_publication_yields_to_existing_stream_traffic(ready, monkeypatch):
    from acp_gateway.connectors import offline_upload

    publisher, service, args = ready
    session = publisher.bind(*args)
    relay = RelayPeer(None, uuid4(), ["test"], offline_uploader=session)
    relay.outbox.put_nowait(("existing", 8, True, asyncio.get_running_loop().create_future(), None))
    monkeypatch.setattr(offline_upload, "claim", lambda *a, **k: pytest.fail("busy relay"))
    assert not await session.poll(relay)
    assert relay.outbox.qsize() == 1 and service.status()["idle_observed"]


@pytest.mark.parametrize("change", ["expiry", "rollback", "monotonic", "cancelled"])
async def test_writer_rechecks_deadline_after_previous_slow_send(change, monkeypatch):
    from types import SimpleNamespace

    from acp_gateway.connectors import relay
    from acp_gateway.connectors.protocol import Ping

    start, release = asyncio.Event(), asyncio.Event()
    wires = []

    async def hold(text):
        if not wires:
            start.set()
            await release.wait()
        wires.append(text)

    peer = RelayPeer(SimpleNamespace(send=hold), uuid4(), ["test"])
    packet = message(peer.epoch)
    clock = [packet.until - 1, 300.0]
    monkeypatch.setattr(
        relay, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[1])
    )
    writer = asyncio.create_task(peer._write())
    first = peer.enqueue(Ping(sequence=0))
    try:
        await asyncio.wait_for(start.wait(), 3)
        submitted = peer.enqueue(packet, offline_budget=active_lifetime())
        if change == "expiry":
            clock[0] += 1
        elif change == "rollback":
            clock[0] -= 1
        elif change == "monotonic":
            clock[1] += 1
        else:
            submitted.cancel()
        release.set()
        await first
        await asyncio.wait_for(asyncio.gather(submitted, return_exceptions=True), 3)
        await asyncio.wait_for(peer.send(Ping(sequence=1)), 3)
        assert wires == [encode_frame(Ping(sequence=i)) for i in [0, 1]]
        assert peer.out_controls == 0
        if change != "cancelled":
            assert isinstance(submitted.exception(), TimeoutError)
    finally:
        release.set()
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
