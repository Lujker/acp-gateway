"""Local listener diagnostics. No network traffic or platform services."""

import asyncio
import errno
import ipaddress
import socket
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import mesh, network_change
from acp_gateway.connectors import mesh_lan as lan

PRIVATE = "PRIVATE-NODE-192.168.10.3:8768"
PRIMARY = lan.Link(PRIVATE, ipaddress.IPv4Interface("192.168.10.3/24"), 0)
SECOND = lan.Link("PRIVATE-2", ipaddress.IPv4Interface("192.168.11.3/24"), 1)
PROBLEM = "LAN discovery listener issue"
WAIT = "LAN discovery waiting"
READY = "LAN discovery listener restored"


class Log:
    def __init__(self):
        self.events = []

    def info(self, message, **fields):
        self.events.append(("info", message, fields))

    def warning(self, message, **fields):
        self.events.append(("warning", message, fields))


class Endpoint:
    def __init__(self, *_):
        self.closed = False

    def close(self):
        self.closed = True

    def setblocking(self, flag):
        assert flag is False

    def setsockopt(self, level, option, value):
        if option == socket.IP_ADD_MEMBERSHIP and level == socket.IPPROTO_IP:
            raise OSError(PRIVATE)

    def bind(self, address):
        pass


@pytest.fixture
def lab(monkeypatch):
    log = Log()
    state = SimpleNamespace(
        links=[PRIMARY],
        current=True,
        missed=set(),
        fail={},
        udp=None,
        starts=[],
        reads=0,
        events=log.events,
    )
    pair = SimpleNamespace(current=lambda: state.current)
    discovery = lan.Discovery((), {PRIVATE: pair}, {PRIVATE})

    async def start(host):
        state.starts.append(host)
        if host in state.fail:
            raise state.fail[host]
        return Endpoint()

    async def quiet():
        await asyncio.Event().wait()

    def join(sock, active):
        assert not sock.closed
        return set(active) - state.missed

    def listen(active, port):
        state.reads += 1
        if state.udp:
            raise state.udp
        sock = Endpoint()
        return sock, join(sock, active)

    responder = lan.Responder(discovery, 8768, start, lambda: True)
    state.listener = responder
    monkeypatch.setattr(network_change, "listen", lambda: None)
    monkeypatch.setattr(lan, "links", lambda _: state.links)
    monkeypatch.setattr(lan, "_listen", listen)
    monkeypatch.setattr(lan, "_join", join)
    monkeypatch.setattr(lan, "get_logger", lambda _: log)
    monkeypatch.setattr(mesh, "get_logger", lambda _: log)
    monkeypatch.setattr(responder, "_respond", quiet)
    yield state
    assert "PRIVATE" not in repr(log.events)
    assert "192.168" not in repr(log.events) and "8768" not in repr(log.events)


def problem(reason, *, partial=False):
    return "warning", PROBLEM, {"reason": reason, "partial": partial}


def wait(reason):
    return "info", WAIT, {"reason": reason}


def restored():
    return "info", READY, {}


@pytest.mark.parametrize("protocol", ["tcp", "udp"])
@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (errno.EADDRINUSE, "in-use"),
        (10048, "in-use"),
        (errno.EACCES, "denied"),
        (errno.EPERM, "denied"),
        (10013, "denied"),
        (errno.EADDRNOTAVAIL, "open-failed"),
        (None, "open-failed"),
    ],
)
async def test_failure_logged_once_then_rearmed_after_stable_recovery(lab, protocol, code, reason):
    r = lab.listener
    fault = OSError(code, PRIVATE)
    expected = problem(protocol + "-" + reason)
    try:
        for i in range(2):
            if protocol == "tcp":
                lab.fail[PRIMARY.host] = fault
            else:
                lab.udp = fault
                if i:
                    await r._stop_udp()
            for _ in range(6):
                await r._refresh()
                assert not r.listening
            assert lab.events == [expected, restored()] * i + [expected]
            lab.fail.clear()
            lab.udp = None
            await r._refresh()
            assert r.listening and lab.events[-1] == expected
            for _ in range(3):
                await r._refresh()
            assert lab.events == [expected, restored()] * (i + 1)
            if protocol == "tcp":
                await r._stop_udp()
                r._servers.pop(PRIMARY).close()
    finally:
        await r.close()


async def test_changed_failure_and_inventory_do_not_announce_early_success(lab):
    r = lab.listener
    try:
        lab.links = None
        await r._refresh()
        lab.links = []
        await r._refresh()
        lab.links = [PRIMARY]
        lab.current = False
        await r._refresh()
        assert not lab.starts
        assert not r.listening
        lab.current = True
        lab.fail[PRIMARY.host] = OSError(errno.EADDRINUSE, PRIVATE)
        await r._refresh()
        lab.fail.clear()
        lab.udp = OSError(errno.EACCES, PRIVATE)
        await r._refresh()
        lab.udp = None
        await r._refresh()
        assert r.listening
        # A transient inventory failure cannot confirm recovery.
        lab.links = None
        await r._refresh()
        assert not r.listening
        assert lab.events == [
            problem("inventory-unavailable"),
            wait("no-matching-interface"),
            wait("no-current-pair"),
            problem("tcp-in-use"),
            problem("udp-denied"),
        ]
        lab.links = [PRIMARY]
        await r._refresh()
        assert r.listening and lab.events[-1] == restored()
        assert lab.reads == 2
    finally:
        await r.close()


async def test_partial_join_and_bind_keep_working_socket_and_independent_diagnostics(lab):
    r = lab.listener
    try:
        lab.links = [PRIMARY, SECOND]
        lab.missed.add(SECOND)
        await r._refresh()
        assert r.listening and r._members == {PRIMARY}
        first, reader, server = r._udp, r._reader, r._servers[PRIMARY]
        for _ in range(12):
            await r._refresh()
        assert lab.events == [problem("multicast-partial", partial=True)]
        lab.missed.clear()
        await r._refresh()
        assert lab.events[-1] == restored()
        assert r._udp is first and r._reader is reader and not first.closed
        lab.links = [PRIMARY]
        await r._refresh()
        next_udp = r._udp
        lab.links = [PRIMARY, SECOND]
        lab.fail[SECOND.host] = OSError(errno.EADDRINUSE, PRIVATE)
        for _ in range(12):
            await r._refresh()
        assert lab.events == [
            problem("multicast-partial", partial=True),
            restored(),
            problem("tcp-in-use", partial=True),
        ]
        assert r.listening and r._udp is next_udp
        assert not next_udp.closed and r._servers[PRIMARY] is server
        lab.fail.clear()
        await r._refresh()
        await r._refresh()
        assert lab.events[-1] == restored() and len(lab.events) == 4
        assert r._members == {PRIMARY, SECOND}
    finally:
        await r.close()


async def test_total_join_failure_is_not_a_udp_bind_failure(lab, monkeypatch):
    r = lab.listener
    with monkeypatch.context() as patch:
        patch.setattr(lan, "socket", SimpleNamespace(**{**vars(socket), "socket": Endpoint}))
        patch.setattr(lan, "_listen", REAL_LISTEN)
        patch.setattr(lan, "_join", REAL_JOIN)
        try:
            await r._refresh()
            assert not r.listening
            assert lab.events == [problem("multicast-unavailable")]
        finally:
            await r.close()


REAL_LISTEN = lan._listen
REAL_JOIN = lan._join


async def test_reader_failure_does_not_repeat_or_announce_recovery_on_each_restart(
    lab, monkeypatch
):
    r = lab.listener

    async def fail(*args):
        raise OSError(PRIVATE)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio.get_running_loop(), "sock_recvfrom", fail)
            patch.setattr(r, "_respond", lan.Responder._respond.__get__(r))
            for _ in range(4):
                await r._refresh()
                await asyncio.wait_for(r._reader, timeout=1)
                assert not r.listening
        assert lab.events == [problem("udp-read-failed")]
        await r._refresh()
        await r._refresh()
        assert r.listening and lab.events == [problem("udp-read-failed"), restored()]
    finally:
        await r.close()


async def test_mesh_does_not_announce_active_when_no_link_is_listening(lab):
    lab.links = []
    network = SimpleNamespace(
        settings=SimpleNamespace(listen=mesh.LanListener(discovery="lan")),
        contexts=SimpleNamespace(server=object()),
        node="safe",
        discovery=lab.listener.discovery,
        _listen=lab.listener._start,
        _ready=lambda: True,
        _admitting=False,
        _active=set(),
        _probe=None,
    )
    async with mesh.MeshNetwork.forwarding(network):
        assert not network._responder.listening and network._admitting
    assert lab.events == [wait("no-matching-interface")]
    assert not network._admitting


async def test_lan_notice_during_first_snapshot_is_not_lost(lab, monkeypatch):
    # A change between enumerating the interfaces and opening the first
    # socket must be seen even before the background task gets to run.
    closed = []
    opened = asyncio.Event()
    register = []
    listener = lab.listener
    start = listener._start

    def subscribe():
        source = network_change.Changes(lambda: closed.append(True))
        register.append(source)
        return source

    async def move(host):
        if host == PRIMARY.host:
            lab.links = [SECOND]
            for source in register:
                source.changed()
        else:
            opened.set()
        return await start(host)

    monkeypatch.setattr(listener, "_start", move)
    monkeypatch.setattr(network_change, "listen", subscribe)
    try:
        await listener.start()
        assert listener.listening and lab.starts == [PRIMARY.host]
        await asyncio.wait_for(opened.wait(), 1.5)
        assert lab.starts == [PRIMARY.host, SECOND.host]
        assert len(register) == 1
    finally:
        await listener.close()
    assert closed == [True]


@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError, None])
async def test_lan_notice_closed_even_if_watcher_never_runs(lab, monkeypatch, failure):
    listener = lab.listener
    closed = []
    source = network_change.Changes(lambda: closed.append(True))
    monkeypatch.setattr(network_change, "listen", lambda: source)
    if failure:

        async def fail():
            raise failure()

        monkeypatch.setattr(listener, "_refresh", fail)
        with pytest.raises(failure):
            await listener.start()
    else:
        await listener.start()
        await listener.close()
    assert closed == [True]
    await listener.close()
    assert closed == [True]
    source.changed()
    assert source.latest is None


async def test_lan_notice_rechecks_current_consent_before_opening(lab, monkeypatch):
    source = network_change.Changes(lambda: None)
    monkeypatch.setattr(network_change, "listen", lambda: source)
    listener = lab.listener
    try:
        await listener.start()
        sock = listener._udp
        lab.current = False
        lab.links = [SECOND]
        await asyncio.to_thread(source.changed)
        async with asyncio.timeout(1.5):
            while not sock.closed:
                await asyncio.sleep(0.01)
        assert not listener.listening and not listener._servers
        assert lab.starts == [PRIMARY.host] and lab.events == [wait("no-current-pair")]
    finally:
        await listener.close()
