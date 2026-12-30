"""Keep the original, local lifetime through publication and the last WSS queue."""

import asyncio
import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.config import load_config
from acp_gateway.connectors import offline, offline_clock
from acp_gateway.connectors import offline_publication as pub
from acp_gateway.connectors.offline_storage import journal
from acp_gateway.connectors.offline_upload import OfflinePublisher
from acp_gateway.connectors.protocol import Ping, encode_frame
from acp_gateway.connectors.relay import RelayPeer
from fakes.offline import TOKEN, enrolled, report

UTC = 1_798_000_000
TICK = 765432100 * offline_clock.NS + 34


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = enrolled(tmp_path)
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw["connector"] = {"publish_offline_results": True}
    cfg.config_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(cfg.config_path, cfg.env_file)
    clock = SimpleNamespace(utc=UTC, tick=TICK)
    monkeypatch.setattr(offline, "now", lambda: clock.utc)
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: clock.tick)
    offline.execute(cfg, "enable", ttl=60)
    job = offline.execute(cfg, "prepare", ttl=2)["task_id"]
    report(tmp_path)
    assert offline.execute(cfg, "run", task_id=job)["state"] == "succeeded"
    clock.tick += 10 * offline_clock.NS
    clock.utc += 8
    pub.delivery(cfg, "publish", job, ttl=20)
    return cfg, job, clock


@pytest.mark.parametrize("sent", [False, True])
def test_waiting_cannot_extend_publication_until_the_next_utc_tick(local, sent):
    cfg, job, clock = local
    owner = offline._owner(cfg)
    if sent:
        frame = pub.claim(cfg, owner, uuid4(), threading.Event())
        assert frame and str(TICK) not in encode_frame(frame)
    clock.tick += 20 * offline_clock.NS
    clock.utc += 16
    assert pub.claim(cfg, owner, uuid4(), threading.Event()) is None
    status = pub.delivery(cfg, "delivery", job)["delivery"]
    assert status == ("expired_unconfirmed" if sent else "expired")
    assert pub.delivery(cfg, "publish", job)["delivery"] == status


def test_expiry_during_save_never_submits_and_keeps_possible_previous_delivery(local, monkeypatch):
    cfg, job, clock = local
    calls = []
    original = pub._check

    def at_commit(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(1)
        if len(calls) == 2:
            clock.tick += 20 * offline_clock.NS

    monkeypatch.setattr(pub, "_check", at_commit)

    def submit(*args):
        pytest.fail("the publication expired before submission")

    assert pub.claim(cfg, offline._owner(cfg), uuid4(), threading.Event(), submit=submit) is None
    assert len(calls) == 2
    assert pub.delivery(cfg, "delivery", job)["delivery"].startswith("expired")


@pytest.mark.parametrize(
    "event", ["elapsed", "reset", "unavailable", "rollback", "busy", "replaced"]
)
async def test_elapsed_limit_reaches_the_actual_wss_writer(local, monkeypatch, event):
    from acp_gateway.connectors import relay

    cfg, job, clock = local
    monkeypatch.setattr(
        relay, "time", SimpleNamespace(time=lambda: clock.utc, monotonic=lambda: 20.0)
    )
    launch = offline.ConnectorLaunch.from_saved(cfg)
    publisher = OfflinePublisher(cfg, launch, TOKEN, SimpleNamespace(token=None))
    session = publisher.bind(launch.hello(cfg), launch.dispatcher_url, TOKEN, None)
    sent = []

    async def write(text):
        sent.append(text)

    peer = RelayPeer(SimpleNamespace(send=write), uuid4(), ["test"], offline_uploader=session)
    waiting = asyncio.Event()
    loop = asyncio.get_running_loop()

    def record(*args, **kwargs):
        result = pub.claim(*args, **kwargs)
        # Enqueue runs while claim still owns the lease. Take the competing
        # lease after claim releases it, but before starting the WSS writer.
        if result is not None:
            loop.call_soon_threadsafe(waiting.set)
        return result

    monkeypatch.setattr("acp_gateway.connectors.offline_upload.claim", record)
    polling = asyncio.create_task(session.poll(peer))
    writer = None
    try:
        await asyncio.wait_for(waiting.wait(), 8)
        assert peer.outbox.qsize() == 1
        block = journal(cfg.settings.resolved_data_dir())
        with block if event in ("busy", "replaced") else nullcontext():
            clock.tick = {
                "elapsed": clock.tick + 20 * offline_clock.NS,
                "unavailable": None,
            }.get(event, 1)
            if event == "rollback":
                clock.utc -= 2
            writer = asyncio.create_task(peer._write())
            await asyncio.wait_for(peer.send(Ping(sequence=42)), 3)
            assert sent == [encode_frame(Ping(sequence=42))]
            assert not await asyncio.wait_for(polling, 8)
        if event in ("elapsed", "unavailable"):
            clock.tick = TICK + 31 * offline_clock.NS
            assert pub.delivery(cfg, "delivery", job)["delivery"] == "expired_unconfirmed"
        else:
            clock.tick = TICK + 26 * offline_clock.NS
            if event == "replaced":
                offline.execute(cfg, "disable")
                offline.execute(cfg, "enable", ttl=52)
            clock.utc = UTC + 24
            if event in ("busy", "replaced"):
                # The same publisher must retire the old generation even on a new session.
                replacement = publisher.bind(launch.hello(cfg), launch.dispatcher_url, TOKEN, None)
                assert not await asyncio.wait_for(replacement.poll(peer), 6)
                assert sent == [encode_frame(Ping(sequence=42))]
            assert pub.claim(cfg, offline._owner(cfg), uuid4(), threading.Event()) is None
            assert offline.execute(cfg, "status")["enabled"] == (event == "replaced")
            assert pub.delivery(cfg, "delivery", job)["delivery"] in {
                "expired_unconfirmed",
                "stopped_unconfirmed",
            }
        assert peer.out_controls == 0
    finally:
        tasks = [t for t in (writer, polling) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def test_elapsed_cancellation_is_a_valid_terminal_summary(local):
    cfg, _, clock = local
    task = offline.execute(cfg, "prepare", ttl=1)["task_id"]
    clock.tick += offline_clock.NS
    stopped = offline.execute(cfg, "run", task_id=task)
    assert stopped["state"] == "cancelled" and stopped["updated_at"] < stopped["expires_at"]
    pub.delivery(cfg, "publish", task)
    frames = [pub.claim(cfg, offline._owner(cfg), uuid4(), threading.Event()) for _ in range(2)]
    frame = next(f for f in frames if f.report.task_id == task)
    assert frame.report.state == "cancelled" and not frame.report.result
    assert "tick" not in encode_frame(frame)


@pytest.mark.parametrize("phase", ["admission", "receipt", "clock_reset"])
async def test_repeated_stop_keeps_busy_until_publication_lease_exits(local, monkeypatch, phase):
    from contextlib import contextmanager

    from acp_gateway.connectors import offline_storage
    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.protocol import OfflineAck

    cfg, job, _ = local
    launch = offline.ConnectorLaunch.from_saved(cfg)
    service = ConnectorMaintenance([], {})
    publisher = OfflinePublisher(cfg, launch, TOKEN, service)
    service.services.append(publisher)
    session = publisher.bind(launch.hello(cfg), launch.dispatcher_url, TOKEN, None)
    peer = RelayPeer(None, uuid4(), ["test"], offline_uploader=session)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def hold():
        calls.append(phase)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(12)
        finished.set()

    if phase == "admission":
        send = session._submit

        def delay(*args):
            hold()
            return send(*args)

        monkeypatch.setattr(session, "_submit", delay)
    else:
        opens = []

        @contextmanager
        def delayed(data):
            with journal(data) as current:
                opens.append(phase)
                yield current
                # Publication claims before acknowledging. The clock reset
                # uses the storage module's journal directly in cleanup.
                if phase == "clock_reset" or len(opens) == 2:
                    hold()

        target = offline_storage if phase == "clock_reset" else pub
        monkeypatch.setattr(target, "journal", delayed)

    task = asyncio.create_task(session.poll(peer))
    try:
        if phase != "admission":
            await asyncio.wait_for(peer.outbox.get(), 8)
            frame, sent, _, budget = session.pending
            if phase == "clock_reset":
                budget.reset.set()
                sent.set_exception(OSError("link closed"))
            else:
                sent.set_result(None)
                session.receive(
                    OfflineAck(
                        epoch=frame.epoch, request=frame.request, task_id=job, status="stored"
                    )
                )
        await asyncio.wait_for(entered.wait(), 8)
        states = []
        for _ in range(3):
            task.cancel()
            for _ in range(5):
                await asyncio.sleep(0)
            states.append((task.done(), service.status()["pending_requests"]))
        assert not finished.is_set()
    finally:
        release.set()
        (result,) = await asyncio.gather(task, return_exceptions=True)
    assert states == [(False, 1)] * 3
    assert isinstance(result, asyncio.CancelledError) and finished.is_set()
    assert calls == [phase] and peer.outbox.empty()
    assert service.status()["idle_observed"] and session.pending is None
    state = pub.delivery(cfg, "delivery", job)["delivery"]
    if phase == "admission":
        assert state == "queued"
    elif phase == "receipt":
        assert state == "delivered"
    else:
        assert not offline.execute(cfg, "status")["enabled"]
        assert state in ("expired_unconfirmed", "stopped_unconfirmed")
