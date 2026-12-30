"""A phone gets one existing report, current rights and no credential over pinned TLS."""

import asyncio
import struct
from contextlib import asynccontextmanager

import pytest

from acp_gateway.connectors import offline, offline_wire
from acp_gateway.connectors.offline_contact import Contact
from acp_gateway.connectors.offline_share import _discovery, share
from fakes.offline import SAMPLE
from integration.test_offline_share import island as island
from integration.test_offline_share import job as job
from integration.test_offline_share import offer, remote, task_port
from integration.test_offline_share import pcs as pcs

PROTOCOL = "acpgw-offline-task/2"
EMPTY = bytes(16)


@asynccontextmanager
async def phone(pcs, port):
    # The desktop CLI continues to offer only v1. Use a distinct client context.
    src = Contact.open(pcs.home, "mini", server=False)
    src.context.set_alpn_protocols([PROTOCOL, "acpgw-offline-task/1"])
    sock = await _discovery(src, pcs.remote).connect(src.peer, port)
    reader, writer = await asyncio.open_connection(
        sock=sock, server_hostname=sock.getpeername()[0], ssl=src.context, ssl_handshake_timeout=2
    )
    try:
        assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == PROTOCOL
        yield reader, writer, await asyncio.wait_for(reader.readexactly(16), 3)
    finally:
        writer.close()
        await writer.wait_closed()


async def probe(pcs, port, job, op="show", tag=EMPTY, *, denied=False):
    async with phone(pcs, port) as (r, w, nonce):
        command = offline_wire.request(nonce, op, job)
        w.write(command + tag)
        await w.drain()
        reply = await asyncio.wait_for(r.read(), 6)
        if denied:
            assert not reply
            return
        assert len(reply) == 115
        result = offline_wire.unpack(command, reply[:70], "mini")
        generation, flags, issued, expiry, observed, access, task = struct.unpack(
            "!16sBQQQHH", reply[70:]
        )
        assert 0 <= access <= expiry - observed
        assert 0 <= task <= max(0, result["expires_at"] - observed)
        assert issued <= observed < expiry <= issued + 600
        assert generation != EMPTY
        return result, generation, flags, expiry


async def test_phone_view_keeps_v1_working_and_refuses_outside_the_grant(pcs, island, job):
    other = offline.execute(pcs.mini, "prepare")["task_id"]
    grant = offer(pcs, job, ttl=60)
    async with task_port() as port, share(grant, pcs.local, port):
        state, tag, rights, expiry = await probe(pcs, port, job)
        assert rights == 1 and expiry == grant.expires
        assert tag != grant._marker
        assert state == await remote(pcs, port, "show", job)
        for op in ("run", "request", "cancel", "agent-run", "agent-show"):
            await probe(pcs, port, job, op, tag, denied=True)
        await probe(pcs, port, other, denied=True)
        assert offline.execute(pcs.mini, "show", task_id=job)["state"] == "prepared"


async def test_offer_replaced_between_read_and_action_prevents_old_tap(pcs, island, job):
    async with task_port() as port:
        async with share(offer(pcs, job, allow_cancel=True), pcs.local, port):
            _, old, rights, _ = await probe(pcs, port, job)
            assert rights == 5
        async with share(offer(pcs, job, allow_cancel=True, allow_run=True), pcs.local, port):
            await probe(pcs, port, job, "cancel", old, denied=True)
            status, new, rights, _ = await probe(pcs, port, job)
            assert new != old and rights == 7 and status["state"] == "prepared"
            result, session, rights, _ = await probe(pcs, port, job, "cancel", new)
            assert session == new and rights == 1 and result["state"] == "cancelled"
            assert result == await remote(pcs, port, "show", job)


@pytest.mark.parametrize("approve", [True, False])
async def test_phone_confirmation_is_a_one_use_question_on_the_pc(pcs, island, job, approve):
    grant = offer(pcs, job, confirm_run=True)
    async with task_port() as port, share(grant, pcs.local, port) as owner:
        _, tag, rights, _ = await probe(pcs, port, job)
        assert rights == 9
        result, _, rights, _ = await probe(pcs, port, job, "request", tag)
        assert result["confirmation"] == "requested" and result["state"] == "prepared"
        assert rights == 17 and grant.pending is not None
        assert (await probe(pcs, port, job))[2] == 17
        await probe(pcs, port, job, "request", tag, denied=True)
        await owner.decide(grant.pending, approve=approve)
        state, _, rights, _ = await probe(pcs, port, job)
        assert rights == 1
        assert state["state"] == ("succeeded" if approve else "prepared")
        assert state.get("result") == (SAMPLE if approve else None)


async def test_revoke_after_tls_before_request_discloses_no_receipt(pcs, island, job):
    grant = offer(pcs, job, allow_run=True)
    async with task_port() as port, share(grant, pcs.local, port):
        _, tag, _, _ = await probe(pcs, port, job)
        async with phone(pcs, port) as (r, w, nonce):
            await asyncio.to_thread(offline.execute, pcs.mini, "disable")
            await asyncio.to_thread(offline.execute, pcs.mini, "enable")
            w.write(offline_wire.request(nonce, "run", job) + tag)
            await w.drain()
            assert await asyncio.wait_for(r.read(), 3) == b""
        assert not grant.live()


async def test_lost_reply_uses_show_only_without_reading_again(pcs, island, job, monkeypatch):
    grant = offer(pcs, job, allow_run=True)
    original = asyncio.StreamWriter.write
    lost = []

    def intercept(writer, data):
        if len(data) == 115 and data[32] == 1:
            lost.append(True)
            writer.transport.abort()
            return
        return original(writer, data)

    async with task_port() as port, share(grant, pcs.local, port):
        _, tag, _, _ = await probe(pcs, port, job)
        monkeypatch.setattr(asyncio.StreamWriter, "write", intercept)
        with pytest.raises((OSError, asyncio.IncompleteReadError)):
            async with phone(pcs, port) as (r, w, nonce):
                w.write(offline_wire.request(nonce, "run", job) + tag)
                await w.drain()
                await asyncio.wait_for(r.readexactly(115), 5)
        assert lost == [True]
        monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("read twice"))
        island.client = "127.0.0.8"
        data, _, rights, _ = await probe(pcs, port, job)
        assert data["task_id"] == job and data["result"] == SAMPLE and rights == 1
