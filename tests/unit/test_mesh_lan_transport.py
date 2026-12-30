"""An address hint never substitutes for the existing mTLS peer check."""

import asyncio
import ipaddress
import socket
from dataclasses import replace
from types import SimpleNamespace

import pytest

from acp_gateway.connectors.mesh_lan_keys import Pair
from acp_gateway.connectors.mesh_lan_links import Link
from acp_gateway.connectors.offline_clock import NS

PC = Pair(b"p" * 32, b"r" * 32, b"K" * 32, 3310000000, ())
RELAY = replace(PC, local=PC.remote, remote=PC.local)
SRC = ("192.168.10.2", 41021)
DST = ("192.168.10.3", 41022)
SERVICE = 8768


def at(seconds):
    return lambda: round(seconds * NS)


def link(ip, name="wifi", cost=0):
    return Link(name, ipaddress.IPv4Interface(ip + "/24"), cost)


def test_fresh_bound_exchange_without_public_metadata():
    from acp_gateway.connectors.mesh_lan_protocol import Gate, query, reply, verified

    home = link(DST[0])
    q = query(PC, SRC, SERVICE)
    assert len(q) == 52 and q != query(PC, SRC, SERVICE)
    receiver = Gate({"relay-client": RELAY}, SERVICE)
    assert receiver.receive(q, SRC, [home], 1) == ("relay-client", home)
    ans = reply(RELAY, q, DST)
    assert len(ans) == len(q)
    for data in (q, ans):
        for value in (
            b"relay-client",
            PC.local,
            PC.remote,
            PC.secret,
            SRC[0].encode(),
            DST[0].encode(),
        ):
            assert value not in data
    assert verified(PC, q, ans, DST)
    assert not verified(RELAY, q, ans, DST)
    assert not verified(PC, q, q, DST)
    assert not verified(PC, q, ans, ("192.168.10.9", DST[1]))
    assert not verified(PC, q, ans, (DST[0], DST[1] + 1))
    assert not verified(PC, query(PC, SRC, SERVICE), ans, DST)
    assert not verified(replace(PC, secret=b"n" * 32), q, ans, DST)
    assert receiver.receive(q, SRC, [home], 2) is None
    assert not receiver.allowed("relay-client", SRC[0], DST[0], at(2))
    receiver.sent("relay-client", SRC[0], home, 2 * NS)
    assert receiver.allowed("relay-client", SRC[0], DST[0], at(3))
    assert not receiver.allowed("other", SRC[0], DST[0], at(3))
    assert not receiver.allowed("relay-client", DST[0], SRC[0], at(3))
    assert not receiver.allowed("relay-client", SRC[0], DST[0], at(10))


def test_silence_on_wrong_source_key_or_scope_and_untrusted_input():
    from acp_gateway.connectors.mesh_lan_protocol import Gate, query, reply, verified

    local = link(DST[0])
    q = query(PC, SRC, SERVICE)
    ok = reply(RELAY, q, DST)
    for pair in (
        PC,
        replace(RELAY, local=b"x" * 32),
        replace(RELAY, expires=0),
        replace(RELAY, secret=b"y" * 32),
    ):
        assert Gate({"pc": pair}, SERVICE).receive(q, SRC, [local], 0) is None
    assert Gate({"pc": RELAY}, SERVICE + 1).receive(q, SRC, [local], 0) is None
    gate = Gate({"pc": RELAY}, SERVICE)
    for where in [
        ("192.168.10.5", SRC[1]),
        (SRC[0], SRC[1] + 1),
        ("192.168.12.3", SRC[1]),
        ("127.0.0.1", 55),
        ("192.168.10.255", 40000),
    ]:
        assert gate.receive(q, where, [local], 0) is None
    for bad in (b"", b"Q" * 52, b"x" * 8192, q[:-1], q + b"x", q[:20] + b"0" * 32, ok):
        assert gate.receive(bad, SRC, [local], 0) is None
    for bad in (b"", b"x" * 8192, ok[:-1], ok + b"x", ok[:20] + b"0" * 32, q):
        assert not verified(PC, q, bad, DST)
    assert gate.receive(q, SRC, [], 0) is None
    assert gate.receive(q, SRC, [local], 0) == ("pc", local)


def test_bounded_work_and_no_implicit_authority(monkeypatch):
    from acp_gateway.connectors.mesh_lan_protocol import Gate, query

    gate = Gate({"pc": RELAY}, SERVICE)
    local = link(DST[0])
    burst = [query(PC, SRC, SERVICE) for _ in range(80)]
    assert sum(gate.receive(q, SRC, [local], 10) is not None for q in burst) == 8
    for q in burst:
        assert gate.receive(q, SRC, [local], 10.9) is None
    assert gate.receive(burst[0], SRC, [local], 11.5) is None
    assert gate.receive(burst[-1], SRC, [local], 11.5) == ("pc", local)
    gate.sent("pc", SRC[0], local, round(11.5 * NS))
    assert gate.allowed("pc", SRC[0], DST[0], at(11.5))
    monkeypatch.setattr(Pair, "current", lambda _self: False)
    assert gate.receive(query(PC, SRC, SERVICE), SRC, [local], 12.75) is None
    assert not gate.allowed("pc", SRC[0], DST[0], at(12.75))


async def test_two_interfaces_prefer_cost_then_latency_and_retry_only_tcp_unavailability(
    monkeypatch,
):
    from acp_gateway.connectors import mesh_lan as lan

    first = link(SRC[0], "wifi")
    other = link("192.168.11.2", "usb", 10)
    calls = []
    seen = []

    async def find(local, pair, port, clock):
        assert port == SERVICE and pair is PC
        seen.append(local)
        return lan.Candidate(
            local,
            DST[0] if local == first else "192.168.11.4",
            0.18 if local == first else 0.02,
            lan._tick(),
        )

    async def dial(choice, port):
        calls.append(choice.link)
        if choice.link == first:
            raise ConnectionRefusedError
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(lan, "links", lambda _: [other, first])
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", dial)
    session = lan.Discovery((), {"mini": PC}, set())
    await session.connect("mini", SERVICE)
    assert set(seen) == {other, first} and calls == [first, other]
    calls.clear()
    other = replace(other, cost=0)
    await session.connect("mini", SERVICE)
    assert calls == [other]


@pytest.mark.parametrize("event", ["moved", "expired", "revoked", "foreign"])
async def test_address_hint_must_still_be_current_before_tcp(event, monkeypatch):
    from acp_gateway.connectors import mesh_lan as lan

    local = link(SRC[0])
    active = [local]

    async def find(*_):
        if event == "moved":
            active.clear()
        if event == "revoked":
            monkeypatch.setattr(Pair, "current", lambda _self: False)
        return lan.Candidate(
            local,
            DST[0] if event != "foreign" else "10.1.1.1",
            0.1,
            lan._tick() - (10 * NS if event == "expired" else 0),
        )

    monkeypatch.setattr(lan, "links", lambda _: list(active))
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", lambda *_: pytest.fail("unusable address"))
    session = lan.Discovery((), {"mini": PC}, set())
    with pytest.raises(ValueError if event == "revoked" else OSError):
        await session.connect("mini", SERVICE)


def test_scoped_listener_and_multicast_sender_without_opening_a_real_socket(
    monkeypatch,
):
    from acp_gateway.connectors import mesh_lan as lan

    class Fake:
        def __init__(self, *args):
            self.opts = []
            self.bound = None
            self.closed = False

        def setsockopt(self, level, name, value):
            self.opts.append((level, name, value))

        def setblocking(self, flag):
            assert not flag

        def bind(self, addr):
            self.bound = addr

        def close(self):
            self.closed = True

    cards = [link(SRC[0]), link("192.168.11.2", "usb")]
    monkeypatch.setattr(lan.socket, "socket", Fake)
    target = lan._destination(SERVICE)
    assert ipaddress.ip_address(target[0]) in ipaddress.ip_network("239.255.0.0/16")
    assert target[1] == SERVICE
    receiver, joined = lan._listen(cards, SERVICE)
    assert joined == set(cards)
    mcast = socket.inet_aton(target[0])
    for card in cards:
        ip = socket.inet_aton(card.host)
        assert (
            socket.IPPROTO_IP,
            socket.IP_ADD_MEMBERSHIP,
            mcast + ip,
        ) in receiver.opts
        sender = lan._sender(card)
        assert sender.bound == (card.host, 0)
        assert (socket.IPPROTO_IP, socket.IP_MULTICAST_IF, ip) in sender.opts
        assert (socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1) in sender.opts
        assert (socket.IPPROTO_IP, socket.IP_TTL, 1) in sender.opts


async def test_one_failed_membership_does_not_remove_other_interfaces(monkeypatch):
    from acp_gateway.connectors import mesh_lan as lan

    first = link(SRC[0], "wifi")
    other = link("192.168.11.2", "usb", 10)
    calls = []

    class Socket:
        def __init__(self, *_):
            self.closed = False

        def setsockopt(self, level, name, val):
            if name == socket.IP_ADD_MEMBERSHIP:
                calls.append(val[-4:])
                if val.endswith(socket.inet_aton(first.host)):
                    raise OSError("adapter went away")

        def setblocking(self, flag):
            pass

        def bind(self, *_):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(lan.socket, "socket", Socket)
    with pytest.raises(OSError):
        lan._listen((first,), SERVICE)
    sock, joined = lan._listen((first, other), SERVICE)
    assert joined == {other}
    assert not sock.closed
    assert calls[-1] == socket.inet_aton(other.host)


async def test_slow_handshake_or_interface_loss_cannot_reuse_a_hint(monkeypatch):
    from acp_gateway.connectors import mesh_lan as lan

    local = link(SRC[0])
    now = [10 * NS]
    choices = [local]
    closed = []

    async def find(*_):
        return lan.Candidate(local, DST[0], 0.1, now[0])

    async def outdated(*_):
        now[0] += 3 * NS
        return SimpleNamespace(close=lambda: closed.append(True))

    async def vanished(*_):
        choices.clear()
        return SimpleNamespace(close=lambda: closed.append(True))

    monkeypatch.setattr(lan, "_tick", lambda: now[0])
    monkeypatch.setattr(lan, "links", lambda _: list(choices))
    monkeypatch.setattr(lan, "_discover", find)
    for dial in [outdated, vanished]:
        session = lan.Discovery((), {"mini": PC}, set())
        monkeypatch.setattr(lan, "_tcp", dial)
        with pytest.raises(OSError):
            await session.connect("mini", SERVICE)
    assert closed == [True, True]


def test_each_discovery_response_admits_only_one_tcp_connection():
    from acp_gateway.connectors.mesh_lan_protocol import Gate

    gate = Gate({"pc": RELAY}, SERVICE)
    link1 = link(DST[0])
    gate.sent("pc", SRC[0], link1, 3 * NS)
    assert gate.allowed("pc", SRC[0], DST[0], at(3.1))
    assert not gate.allowed("pc", SRC[0], DST[0], at(3.2))
    # Separate challenges may be outstanding for a worker and a manual test.
    gate.sent("pc", SRC[0], link1, 5 * NS)
    gate.sent("pc", SRC[0], link1, round(5.1 * NS))
    assert gate.allowed("pc", SRC[0], DST[0], at(5.2))
    assert gate.allowed("pc", SRC[0], DST[0], at(5.3))
    assert not gate.allowed("pc", SRC[0], DST[0], at(5.4))


@pytest.mark.parametrize("event", ["removed", "inventory"])
async def test_other_adapter_churn_or_read_error_keeps_the_healthy_path(event, monkeypatch):
    from acp_gateway.connectors import mesh_lan as lan
    from acp_gateway.connectors import mesh_lan_links

    primary = link(DST[0])
    other = link("192.168.11.3", "usb", 10)
    discovery = lan.Discovery((), {"pc": RELAY}, {"pc"})

    class Socket:
        def close(self):
            pass

    async def serving(*_):
        return Socket()

    async def quiet():
        await asyncio.Event().wait()

    responder = lan.Responder(discovery, SERVICE, serving, lambda: True)
    monkeypatch.setattr(responder, "_respond", quiet)
    monkeypatch.setattr(lan, "_listen", lambda items, port: (Socket(), set(items)))
    monkeypatch.setattr(lan, "links", lambda _: [primary, other])
    cancelled = []

    class Handle:
        def cancel(self):
            cancelled.append(True)

    try:
        await responder._refresh()
        session = Handle()
        responder._streams[session] = ("pc", primary)
        now = lan._tick()
        responder.gate.sent("pc", SRC[0], primary, now)
        responder.gate.sent("pc", "192.168.11.2", other, now)
        if event == "removed":
            monkeypatch.setattr(lan, "links", lambda _: [primary])
            await responder._refresh()
            assert responder.gate.allowed("pc", SRC[0], DST[0], lambda: now + NS // 10)
            assert not responder.gate.allowed(
                "pc", "192.168.11.2", other.host, lambda: now + NS // 10
            )
        else:

            def failed():
                raise OSError("transient adapter read error")

            monkeypatch.setattr(mesh_lan_links, "adapters", failed)
            monkeypatch.setattr(lan, "links", mesh_lan_links.links)
            await responder._refresh()
            assert not cancelled
            assert not responder.gate.allowed("pc", SRC[0], DST[0], lambda: now + NS // 10)
            monkeypatch.setattr(lan, "links", lambda _: [primary, other])
            await responder._refresh()
        assert not cancelled
        monkeypatch.setattr(lan, "links", lambda _: [])
        await responder._refresh()
        assert cancelled == [True]
    finally:
        await responder.close()


@pytest.mark.parametrize("event", ["ok", "withdraw", "address", "age", "cancel", "failed-query"])
async def test_priority_releases_silent_backup_before_handoff(monkeypatch, event):
    """Stop the remaining UDP work before TCP ownership passes to the TLS client."""
    from acp_gateway.connectors import mesh_lan as lan

    first = link(SRC[0])
    standby = link("192.168.11.2", "usb", 9)
    active = [standby, first]
    issued, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls, closed = [], []
    now = [30 * NS]
    sock = SimpleNamespace(close=lambda: closed.append(True))

    async def find(item, pair, port, clock):
        calls.append(item)
        if item == standby:
            issued.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopping.set()
                await release.wait()
                if event == "withdraw":
                    monkeypatch.setattr(Pair, "current", lambda _: False)
                elif event == "address":
                    active.remove(first)
                elif event == "age":
                    now[0] += 2 * NS
                elif event == "failed-query":
                    raise ValueError("lookup failed")
        await issued.wait()
        return lan.Candidate(first, DST[0], 0.1, now[0])

    async def dial(choice, port):
        assert choice.link == first and issued.is_set() and not stopping.is_set()
        return sock

    monkeypatch.setattr(lan, "links", lambda _: list(active))
    monkeypatch.setattr(lan, "_tick", lambda: now[0])
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", dial)
    session = lan.Discovery((), {"mini": PC}, set())
    attempt = asyncio.create_task(session.connect("mini", SERVICE))
    try:
        await asyncio.wait_for(stopping.wait(), 2)
        assert not attempt.done()
        if event == "cancel":
            attempt.cancel()
        release.set()
        if event == "ok":
            assert await attempt is sock
        else:
            error = {
                "cancel": asyncio.CancelledError,
                "withdraw": ValueError,
                "address": OSError,
                "age": OSError,
                "failed-query": ValueError,
            }[event]
            with pytest.raises(error):
                await attempt
        assert closed == ([] if event == "ok" else [True])
        assert session.skipped == int(event in {"address", "age"})
        assert len(calls) == 2 and set(calls) == {standby, first}
    finally:
        release.set()
        attempt.cancel()
        await asyncio.gather(attempt, return_exceptions=True)


@pytest.mark.parametrize("result", ["unavailable", "moved", "denied"])
async def test_priority_keeps_backup_in_flight_until_dial_is_valid(monkeypatch, result):
    from acp_gateway.connectors import mesh_lan as lan

    first = link(SRC[0])
    backup = link("192.168.11.2", "usb", 8)
    active = [first, backup]
    issued, tried = asyncio.Event(), asyncio.Event()
    calls, closed = [], []

    async def find(item, pair, port, clock):
        if item == backup:
            issued.set()
            await tried.wait()
            return lan.Candidate(item, "192.168.11.5", 0.01, lan._tick())
        await issued.wait()
        return lan.Candidate(item, DST[0], 0.12, lan._tick())

    async def dial(choice, port):
        calls.append(choice.link)
        if choice.link == first:
            assert issued.is_set()
            tried.set()
            if result == "unavailable":
                raise OSError
            if result == "denied":
                raise PermissionError
            active.remove(first)
        return SimpleNamespace(close=lambda: closed.append(choice.link), link=choice.link)

    monkeypatch.setattr(lan, "links", lambda _: list(active))
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", dial)
    session = lan.Discovery((), {"mini": PC}, set())
    chosen = await asyncio.wait_for(session.connect("mini", SERVICE), 2)
    assert chosen.link == backup and calls == [first, backup]
    assert closed == ([first] if result == "moved" else [])
    assert session.skipped == int(result != "unavailable")


@pytest.mark.parametrize("cost", [0, 3])
async def test_priority_waits_for_equal_or_preferred_responses(monkeypatch, cost):
    from acp_gateway.connectors import mesh_lan as lan

    early = link(SRC[0], "early", cost)
    later = link("192.168.11.2", "later", 0)
    answered = asyncio.Event()
    dials = []

    async def find(item, pair, port, clock):
        if item == early:
            answered.set()
            return lan.Candidate(item, DST[0], 0.02, lan._tick())
        await answered.wait()
        await asyncio.sleep(0)
        return lan.Candidate(item, "192.168.11.4", 0.12 if cost else 0.01, lan._tick())

    async def dial(choice, port):
        dials.append(choice.link)
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(lan, "links", lambda _: [early, later])
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", dial)
    await lan.Discovery((), {"mini": PC}, set()).connect("mini", SERVICE)
    assert dials == [later]


@pytest.mark.parametrize("event", ["error", "cancel"])
async def test_priority_failure_drains_all_interface_queries(monkeypatch, event):
    from acp_gateway.connectors import mesh_lan as lan

    active = [link(f"192.168.{n}.2", f"usb{n}", n // 2) for n in range(4)]
    ready, waiting = asyncio.Event(), asyncio.Event()
    started, pending = [], set()

    async def find(item, pair, port, clock):
        started.append(item)
        pending.add(asyncio.current_task())
        if len(started) == len(active):
            ready.set()
        try:
            await ready.wait()
            if event == "error" and item == active[0]:
                raise ValueError("lookup failed")
            await waiting.wait()
        finally:
            pending.remove(asyncio.current_task())

    monkeypatch.setattr(lan, "links", lambda _: active)
    monkeypatch.setattr(lan, "_discover", find)
    monkeypatch.setattr(lan, "_tcp", lambda *_: pytest.fail("no address"))
    session = lan.Discovery((), {"mini": PC}, set())
    attempt = asyncio.create_task(session.connect("mini", SERVICE))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        if event == "cancel":
            attempt.cancel()
        with pytest.raises(asyncio.CancelledError if event == "cancel" else ValueError):
            await asyncio.wait_for(attempt, 2)
        assert not pending
    finally:
        waiting.set()
        attempt.cancel()
        await asyncio.gather(attempt, *pending, return_exceptions=True)
