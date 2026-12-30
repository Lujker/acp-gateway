"""Inventory reads are passive. Their lifetime must not become a new LAN permission."""

import asyncio
import ipaddress
import threading
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import mesh_lan as lan
from acp_gateway.connectors import offline_clock

PRIMARY = lan.Link("local", ipaddress.IPv4Interface("192.168.10.3/24"), 0)
MOVED = lan.Link("local", ipaddress.IPv4Interface("192.168.11.3/24"), 0)
REMOTE = "192.168.10.2"
PORT = 8768


@pytest.fixture
def lab(monkeypatch):
    item = SimpleNamespace(queries=[], reads=0, current=True)
    pair = SimpleNamespace(current=lambda: item.current)
    item.discovery = lan.Discovery((), {"peer": pair}, {"peer"})

    async def lookup(link, *_):
        item.queries.append(link)

    monkeypatch.setattr(lan, "_discover", lookup)
    monkeypatch.setattr(lan, "_tcp", lambda *_: pytest.fail("no address"))
    return item


class Delayed:
    def __init__(self, lab, *, crash=False):
        self.lab = lab
        self.crash = crash
        self.loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.finished = asyncio.Event()
        self.resume = threading.Event()

    def __call__(self, _):
        self.lab.reads += 1
        if self.lab.reads != 1:
            return [MOVED]
        self.loop.call_soon_threadsafe(self.started.set)
        try:
            if not self.resume.wait(4):
                raise RuntimeError("test release timed out")
            if self.crash:
                raise RuntimeError("private name 192.168.10.3")
            return [PRIMARY]
        finally:
            self.loop.call_soon_threadsafe(self.finished.set)


async def discover(session):
    with pytest.raises(OSError) as exc:
        await session.connect("peer", PORT)
    assert not isinstance(exc.value, TimeoutError)
    return str(exc.value)


@pytest.mark.parametrize("event", ["timeout", "cancel", "late-error"])
async def test_stalled_local_inventory_does_not_stack_or_publish_its_reply(lab, monkeypatch, event):
    delayed = Delayed(lab, crash=event == "late-error")
    monkeypatch.setattr(lan, "links", delayed)
    first = asyncio.create_task(discover(lab.discovery))
    try:
        await asyncio.wait_for(delayed.started.wait(), 1)
        if event == "cancel":
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            assert "no confirmed" in await asyncio.wait_for(first, 1)
        waiting = await asyncio.wait_for(
            asyncio.gather(*(discover(lab.discovery) for _ in range(4))), 1
        )
        assert all("no confirmed" in reason for reason in waiting)
        assert lab.reads == 1 and not lab.queries
    finally:
        delayed.resume.set()
        await asyncio.wait_for(delayed.finished.wait(), 1)
        await asyncio.gather(first, return_exceptions=True)
    # A new read after the late completion is allowed. The late result cannot
    # stand in for it, even if the worker has already returned.
    assert "peer unavailable" in await discover(lab.discovery)
    assert lab.reads == 2 and lab.queries == [MOVED]


@pytest.mark.parametrize("cancel_one", [False, True])
async def test_only_calls_waiting_before_start_share_an_observation(lab, monkeypatch, cancel_one):
    delayed = Delayed(lab)
    monkeypatch.setattr(lan, "links", delayed)
    first = [asyncio.create_task(discover(lab.discovery)) for _ in range(3)]
    later = []
    try:
        await asyncio.wait_for(delayed.started.wait(), 1)
        if cancel_one:
            first[0].cancel()
        later = [asyncio.create_task(discover(lab.discovery)) for _ in range(3)]
        await asyncio.sleep(0)
    finally:
        delayed.resume.set()
    outcomes = await asyncio.wait_for(asyncio.gather(*first, *later, return_exceptions=True), 2)
    if cancel_one:
        assert isinstance(outcomes.pop(0), asyncio.CancelledError)
    assert all(isinstance(reason, str) and "peer unavailable" in reason for reason in outcomes)
    assert lab.reads == 2
    assert lab.queries.count(PRIMARY) == 3 - int(cancel_one)
    assert lab.queries.count(MOVED) == 3


@pytest.mark.parametrize("problem", ["sleep", "rollback", "unreadable", "native"])
async def test_unusable_inventory_never_starts_udp(lab, monkeypatch, problem):
    ns = [30 * offline_clock.NS]

    def read(_):
        if problem == "sleep":
            ns[0] += 200_000_000
        elif problem == "rollback":
            ns[0] -= 1
        elif problem == "unreadable":
            ns[0] = -1
        else:
            raise RuntimeError("private adapter name")
        return [PRIMARY]

    monkeypatch.setattr(lan, "links", read)
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: ns[0])
    assert "no confirmed" in await discover(lab.discovery)
    assert not lab.queries and lab.discovery.skipped == 1


@pytest.mark.parametrize("revoke", [False, True])
async def test_listener_inventory_timeout_pauses_new_connections(lab, monkeypatch, revoke):
    delayed = Delayed(lab)
    monkeypatch.setattr(lan, "links", delayed)
    responder = lan.Responder(lab.discovery, PORT, None, lambda: True)
    responder._servers[PRIMARY] = SimpleNamespace(close=lambda: None)
    responder._members.add(PRIMARY)
    responder._confirmed = True
    responder._reader = asyncio.create_task(asyncio.Event().wait())
    responder.gate.sent("peer", REMOTE, PRIMARY, lan._tick())
    cancelled = []

    class Existing:
        def cancel(self):
            cancelled.append(True)

    responder._streams[Existing()] = "peer", PRIMARY
    refresh = asyncio.create_task(responder._refresh())
    try:
        await asyncio.wait_for(delayed.started.wait(), 1)
        lab.current = not revoke
        await asyncio.wait_for(refresh, 2)
        assert not responder.listening
        assert not responder.admit_from("peer", REMOTE, PRIMARY.host)
        assert cancelled == ([True] if revoke else [])
        assert not responder.gate._contacts
    finally:
        delayed.resume.set()
        await asyncio.wait_for(delayed.finished.wait(), 1)
        await asyncio.gather(refresh, return_exceptions=True)
        await responder.close()
    assert not responder.listening and not responder._servers


@pytest.mark.parametrize("event", ["timeout", "cancel", "moved"])
async def test_inventory_interruption_after_tcp_closes_the_socket(lab, monkeypatch, event):
    delayed = Delayed(lab)
    closed = []
    calls = 0

    def inventory(_):
        nonlocal calls
        calls += 1
        if calls < 3:
            return [PRIMARY]
        if event == "moved":
            return [MOVED]
        return delayed(())

    async def lookup(item, pair, port, clock):
        return lan.Candidate(item, REMOTE, 0.01, clock.read())

    async def dial(choice, port):
        return SimpleNamespace(close=lambda: closed.append(True))

    monkeypatch.setattr(lan, "links", inventory)
    monkeypatch.setattr(lan, "_discover", lookup)
    monkeypatch.setattr(lan, "_tcp", dial)
    attempt = asyncio.create_task(discover(lab.discovery))
    try:
        if event == "cancel":
            await asyncio.wait_for(delayed.started.wait(), 1)
            attempt.cancel()
            with pytest.raises(asyncio.CancelledError):
                await attempt
        else:
            assert "peer unavailable" in await asyncio.wait_for(attempt, 1)
            assert lab.discovery.skipped == 1
        assert calls == 3 and closed == [True]
    finally:
        delayed.resume.set()
        if event != "moved":
            await asyncio.wait_for(delayed.finished.wait(), 1)
        await asyncio.gather(attempt, return_exceptions=True)


async def test_queued_cancel_never_starts_an_unneeded_second_read(lab, monkeypatch):
    delayed = Delayed(lab)
    monkeypatch.setattr(lan, "links", delayed)
    inventory = lab.discovery.inventory
    current = asyncio.create_task(inventory.current())
    try:
        await asyncio.wait_for(delayed.started.wait(), 1)
        cancelled = asyncio.create_task(inventory.current())
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
    finally:
        delayed.resume.set()
    assert await current == [PRIMARY]
    await asyncio.sleep(0)
    assert lab.reads == 1
    assert await inventory.current() == [MOVED]
    assert lab.reads == 2


async def test_closed_executor_or_clock_failure_cannot_strand_waiters(lab, monkeypatch):
    loop = asyncio.get_running_loop()
    reader = lab.discovery.inventory

    def broken(*args):
        raise RuntimeError("private adapter name")

    async def several():
        calls = (reader.current() for _ in range(6))
        return await asyncio.wait_for(asyncio.gather(*calls), 1)

    with monkeypatch.context() as patch:
        patch.setattr(loop, "run_in_executor", broken)
        assert await several() == [None] * 6
    with monkeypatch.context() as patch:
        times = iter([1] * 6 + [-1])
        patch.setattr(offline_clock, "_elapsed_ns", lambda: next(times))
        assert await several() == [None] * 6
    monkeypatch.setattr(lan, "links", lambda _: [MOVED])
    assert await several() == [[MOVED]] * 6


@pytest.mark.parametrize("event", ["status", "admit", "consent", "query", "ready", "send"])
async def test_sleep_while_inventory_is_pending_stops_admissions(lab, monkeypatch, event):
    from contextlib import nullcontext

    delayed = Delayed(lab)
    monkeypatch.setattr(lan, "links", delayed)
    stamp = [30 * offline_clock.NS]
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: stamp[0])
    responder = lan.Responder(lab.discovery, PORT, None, lambda: True)
    responder._servers[PRIMARY] = SimpleNamespace(close=lambda: None)
    responder._members.add(PRIMARY)
    responder._confirmed = True
    responder._reader = asyncio.create_task(asyncio.Event().wait())
    responder.gate.sent("peer", REMOTE, PRIMARY, stamp[0])
    refresh = asyncio.create_task(responder._refresh())
    sent = []

    def advance():
        stamp[0] += offline_clock.NS
        return True

    async def packet(*_):
        if received:
            raise OSError("end")
        received.append(True)
        return b"local", (REMOTE, 4242)

    received = []

    def prepare(*_):
        if event == "send":
            advance()
        return b"answer"

    try:
        await asyncio.wait_for(delayed.started.wait(), 1)
        if event in {"status", "admit", "query"}:
            advance()
        if event == "status":
            assert not responder.listening
        elif event in {"admit", "consent"}:
            if event == "consent":
                lab.discovery.pairs["peer"].current = advance
            assert not responder.admit_from("peer", REMOTE, PRIMARY.host)
        else:
            if event == "ready":
                responder._ready = advance
            monkeypatch.setattr(asyncio.get_running_loop(), "sock_recvfrom", packet)
            monkeypatch.setattr(responder.gate, "receive", lambda *_: ("peer", PRIMARY))
            sock = SimpleNamespace(
                getsockname=lambda: (PRIMARY.host, PORT),
                sendto=lambda data, dst: sent.append(data) or len(data),
            )
            monkeypatch.setattr(lan, "_sender", lambda _: nullcontext(sock))
            monkeypatch.setattr(lan, "reply", prepare)
            await responder._respond()
            assert not sent
        assert not responder.gate._contacts
        assert not responder.listening
    finally:
        delayed.resume.set()
        await asyncio.wait_for(refresh, 2)
        await responder.close()


@pytest.mark.parametrize("stage", ["before-tcp", "after-tcp", "under-limit"])
async def test_inventory_ticks_are_part_of_the_active_lookup(lab, monkeypatch, stage):
    ns = offline_clock.NS
    time = [30 * ns]
    closed, dials = [], []
    target = 31_950_000_000 if stage == "under-limit" else 32_150_000_000

    def read(_):
        lab.reads += 1
        if lab.reads == (2 if stage == "before-tcp" else 3):
            time[0] = target
        return [PRIMARY]

    def current():
        if time[0] == target:
            # The address by itself looks fresh again after the local policy read.
            time[0] = 31_900_000_000
        return True

    async def lookup(item, pair, port, clock):
        result = lan.Candidate(item, REMOTE, 0.01, clock.read())
        if stage == "before-tcp":
            time[0] = target - 50_000_000
        return result

    async def tcp(*_):
        dials.append(True)
        if stage != "before-tcp":
            time[0] = target - 50_000_000
        return SimpleNamespace(close=lambda: closed.append(True))

    lab.discovery.pairs["peer"].current = current
    monkeypatch.setattr(offline_clock, "_elapsed_ns", lambda: time[0])
    monkeypatch.setattr(lan, "links", read)
    monkeypatch.setattr(lan, "_discover", lookup)
    monkeypatch.setattr(lan, "_tcp", tcp)
    with pytest.raises(OSError):
        await lab.discovery.connect("peer", PORT)
    assert dials == closed == ([] if stage == "before-tcp" else [True])
