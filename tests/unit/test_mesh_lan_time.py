"""Elapsed-time limits must include suspend even if the event-loop clock is paused."""

import asyncio
import ipaddress
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from acp_gateway.connectors import mesh_lan as lan
from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.mesh_lan_protocol import query, reply

NS = offline_clock.NS
PORT = 8768
CLIENT = ("192.168.10.2", 42111)
SERVER = ("192.168.10.3", 42222)
LOCAL = lan.Pair(b"l" * 32, b"r" * 32, b"s" * 32, 3310000000, ())
REMOTE = replace(LOCAL, local=LOCAL.remote, remote=LOCAL.local)


def link(address):
    return lan.Link("local", ipaddress.IPv4Interface(address[0] + "/24"), 0)


@pytest.fixture
def lab(monkeypatch):
    state = SimpleNamespace(now=30 * NS, readable=True, sent=[], dials=[], closed=[])

    def ticks():
        if not state.readable:
            raise OSError("no elapsed clock")
        return state.now

    monkeypatch.setattr(offline_clock, "_elapsed_ns", ticks)
    monkeypatch.setattr(lan, "monotonic", lambda: 30.0)
    return state


@pytest.mark.parametrize(
    ("stage", "gap", "expected"),
    [
        ("udp", 200_000_000 - 1, True),
        ("udp", 200_000_000, False),
        ("late-first", 200_000_000, True),
        ("udp", 15 * NS, False),
        ("udp", -1, False),
        ("retry", 60 * NS, False),
        ("retry", 200_000_000, True),
        ("tcp", 2 * NS - 1, True),
        ("tcp", 2 * NS, False),
        ("tcp", -1, False),
        ("tcp", None, False),
        ("start", None, False),
    ],
)
async def test_paused_clock_cannot_extend_a_lookup(lab, monkeypatch, stage, gap, expected):
    card = link(CLIENT)
    stream = SimpleNamespace(close=lambda: lab.closed.append(True))
    source = SimpleNamespace(getsockname=lambda: CLIENT)

    async def send(sock, data, dst):
        lab.sent.append(data)

    async def read(sock, size):
        if stage == "retry" and len(lab.sent) == 1:
            lab.now += gap
            raise TimeoutError
        if stage == "udp" or (stage == "late-first" and len(lab.sent) == 1):
            lab.now += gap
        return reply(REMOTE, lab.sent[-1], SERVER), SERVER

    async def dial(choice, port):
        lab.dials.append(choice.host)
        if stage == "tcp":
            if gap is None:
                lab.readable = False
            else:
                lab.now += gap
        return stream

    monkeypatch.setattr(lan, "links", lambda _: [card])
    monkeypatch.setattr(lan, "_sender", lambda _: nullcontext(source))
    monkeypatch.setattr(lan, "_tcp", dial)
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "sock_sendto", send)
    monkeypatch.setattr(loop, "sock_recvfrom", read)
    if stage == "start":
        lab.readable = False
    discovery = lan.Discovery((), {"peer": LOCAL}, set())
    if expected:
        assert await discovery.connect("peer", PORT) is stream
        assert len(lab.sent) == (2 if stage in ("retry", "late-first") else 1)
    else:
        with pytest.raises(OSError):
            await discovery.connect("peer", PORT)
        if stage == "udp" and gap == 200_000_000:
            assert len(lab.sent) == 2 and lab.sent[0] != lab.sent[1]
        else:
            assert len(lab.sent) == (0 if stage == "start" else 1)
        if stage in ("tcp", "retry", "start"):
            assert discovery.skipped == 1
    assert lab.dials == ([SERVER[0]] if expected or stage == "tcp" else [])
    assert lab.closed == ([True] if stage == "tcp" and not expected else [])


@pytest.mark.parametrize(
    ("stage", "gap", "expected"),
    [
        ("ready", NS, False),
        ("prepare", 200_000_000, False),
        ("send", 4 * NS, False),
        ("tls", 4 * NS - 1, True),
        ("tls", 4 * NS, False),
        ("tls", -1, False),
        ("tls", None, False),
        ("check", 4 * NS, False),
        ("check", None, False),
        ("start", None, False),
    ],
)
async def test_admission_expires_during_send_tls_or_consent(lab, monkeypatch, stage, gap, expected):
    card = link(SERVER)
    discovery = lan.Discovery((), {"peer": REMOTE}, {"peer"})
    responder = lan.Responder(discovery, PORT, None, lambda: True)
    responder._confirmed = True
    responder._members.add(card)
    responder._servers[card] = object()
    request = query(LOCAL, CLIENT, PORT)

    def advance():
        if gap is None:
            lab.readable = False
        else:
            lab.now += gap

    class EndOfInput(Exception):
        pass

    incoming = [(request, CLIENT)]

    async def read(*_):
        if not incoming:
            raise EndOfInput
        return incoming.pop()

    def send(data, target):
        assert target == CLIENT and data == reply(REMOTE, request, SERVER)
        lab.sent.append(data)
        if stage == "send":
            advance()
        return len(data)

    sock = SimpleNamespace(getsockname=lambda: SERVER, sendto=send)
    monkeypatch.setattr(lan, "_sender", lambda _: nullcontext(sock))
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_recvfrom", read)
    if stage == "start":
        advance()
    if stage == "ready":

        def ready():
            advance()
            return True

        responder._ready = ready
    if stage == "prepare":
        other = "192.168.10.8"
        responder.gate.sent("peer", other, card, lab.now)

        def prepare(*args):
            advance()
            return reply(*args)

        monkeypatch.setattr(lan, "reply", prepare)
    with pytest.raises(EndOfInput):
        await responder._respond()
    assert len(lab.sent) == (0 if stage in ("start", "prepare", "ready") else 1)
    if stage == "prepare":
        assert responder.admit_from("peer", other, SERVER[0])
        responder.forget()
    if stage == "tls":
        advance()
    if stage == "check":

        def consent(_):
            advance()
            return True

        monkeypatch.setattr(lan.Pair, "current", consent)
    assert responder.admit_from("peer", CLIENT[0], SERVER[0]) is expected
    assert bool(responder._streams) is expected
    responder.forget()
    lab.readable = True
    lab.now = max(lab.now, 30 * NS)
    assert not responder.admit_from("peer", CLIENT[0], SERVER[0])


@pytest.mark.parametrize("permitted", [True, False])
def test_second_contact_cannot_reappear_after_consent_check(monkeypatch, permitted):
    card = link(SERVER)
    other = "192.168.10.8"
    gate = lan.Gate({"peer": REMOTE}, PORT)
    gate.sent("peer", CLIENT[0], card, 30 * NS)
    gate.sent("peer", other, card, 31 * NS)
    moments = iter([33 * NS, 36 * NS])
    monkeypatch.setattr(lan.Pair, "current", lambda _: permitted)
    assert not gate.allowed("peer", CLIENT[0], SERVER[0], lambda: next(moments))
    monkeypatch.setattr(lan.Pair, "current", lambda _: True)
    assert not gate.allowed("peer", other, SERVER[0], lambda: 32 * NS)


def test_backward_step_invalidates_contacts_even_if_both_times_look_young():
    card = link(SERVER)
    gate = lan.Gate({"peer": REMOTE}, PORT)
    gate.sent("peer", CLIENT[0], card, 30 * NS)
    assert not gate.allowed("other", CLIENT[0], SERVER[0], lambda: 33 * NS)
    assert not gate.allowed("peer", CLIENT[0], SERVER[0], lambda: 32 * NS)
    assert not gate.allowed("peer", CLIENT[0], SERVER[0], lambda: 33 * NS)
    gate.sent("peer", CLIENT[0], card, 34 * NS)
    assert gate.allowed("peer", CLIENT[0], SERVER[0], lambda: 34 * NS)


@pytest.mark.parametrize("stage", ["dial", "drain"])
async def test_lookup_rejects_clock_step_between_two_address_checks(lab, monkeypatch, stage):
    card = link(CLIENT)
    usb = link(("192.168.11.3", PORT))
    usb = replace(usb, name="usb", cost=2)
    cards = [card, usb] if stage == "drain" else [card]
    issued = asyncio.Event()
    reads = 0

    def inventory(_):
        nonlocal reads
        reads += 1
        if reads == 2:
            lab.now = 31_900_000_000
        return cards

    async def lookup(item, *_):
        if item == usb:
            issued.set()
            try:
                await asyncio.Event().wait()
            finally:
                lab.now = 31_500_000_000
        if stage == "drain":
            await issued.wait()
        return lan.Candidate(item, SERVER[0], 0.02, lab.now)

    async def dial(choice, port):
        lab.dials.append(choice.host)
        if stage == "dial":
            lab.now = 31_500_000_000
        return SimpleNamespace(close=lambda: lab.closed.append(True))

    discovery = lan.Discovery((), {"peer": LOCAL}, set())
    monkeypatch.setattr(lan, "links", inventory)
    monkeypatch.setattr(lan, "_discover", lookup)
    monkeypatch.setattr(lan, "_tcp", dial)
    with pytest.raises(OSError):
        await asyncio.wait_for(discovery.connect("peer", PORT), 2)
    assert lab.dials == [SERVER[0]] and lab.closed == [True]


@pytest.mark.parametrize("event", ["rollback", "unreadable"])
def test_failed_time_observation_disarms_the_entire_lookup(lab, event):
    clock = lan._LookupClock()
    start = clock.read()
    lab.now += 1
    assert clock.recent(start, NS) == start + 1
    lab.readable = event != "unreadable"
    lab.now -= 1
    with pytest.raises(lan._LocalTimingError):
        clock.read()
    lab.readable = True
    lab.now = start + 2
    with pytest.raises(lan._LocalTimingError):
        clock.recent(start, NS)
    assert lan._LookupClock().read() == start + 2
