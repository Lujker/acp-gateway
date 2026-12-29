"""One outstanding read or ACK per negotiated dispatcher connection."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from uuid import uuid4

from acp_gateway.connectors.protocol import ProtocolError, ReceiptReply, ReceiptRequest
from acp_gateway.log import get_logger


class Reconciler:
    def __init__(self, store, registration, *, current, max_chars, on_recovered=None):
        self._store, self._reg = store, registration
        self._on_recovered = on_recovered
        self._current, self._max_chars = current, max_chars
        self._pending = None
        self._wake = asyncio.Event()

    def reserve(self, stream, alias, session, job_id):
        reg = self._reg
        if not self._current():
            raise ProtocolError("inactive receipt owner")
        try:
            ref = self._store.reserve(
                reg.computer_id, reg.generation, reg.connection_id, stream, alias, session, job_id
            )
        except (sqlite3.Error, ValueError):
            raise ProtocolError("unable to bind result ticket") from None
        self._wake.set()
        return ref

    def receive(self, frame: ReceiptReply):
        if self._pending is None:
            return  # late response to a timed-out request
        expected, future = self._pending
        if expected.request != frame.request or future.done():
            return
        if (
            frame.epoch != expected.epoch
            or frame.ticket != expected.ticket
            or (expected.action == "ack" and frame.state not in ("acked", "missing", "unknown"))
        ):
            raise ProtocolError("unexpected result receipt")
        future.set_result(frame)

    async def _query(self, peer, ref, action):
        frame = ReceiptRequest(epoch=peer.epoch, request=uuid4(), ticket=ref, action=action)
        future = asyncio.get_running_loop().create_future()
        self._pending = (frame, future)
        try:
            async with asyncio.timeout(5):
                await peer.send(frame)
                return await future
        finally:
            self._pending = None

    async def sweep(self, peer):
        reg = self._reg
        scope = (reg.computer_id, reg.generation)
        for ref, action in self._store.due(*scope):
            if peer.closed.is_set() or not self._current():
                return
            if ref.alias not in peer.aliases or not self._store.permits(
                *scope, peer.epoch, ref, action
            ):
                self._store.defer(ref, 60)
                continue
            try:
                reply = await self._query(peer, ref, action)
            except TimeoutError:
                self._store.defer(ref)
                continue
            if not self._current() or peer.closed.is_set():
                return
            if (
                action == "read"
                and reply.state == "ready"
                and len(reply.answer) <= self._max_chars
                and self._store.accept(*scope, peer.epoch, ref, reply.answer)
            ):
                # Only a committed response can reach this branch. If the
                # connection drops here a restart can only issue the ACK.
                self._wake.set()
                if self._on_recovered is not None:
                    self._on_recovered(ref.job_id)
                continue
            if (
                action == "ack"
                and reply.state in ("acked", "missing")
                and self._store.acknowledged(*scope, peer.epoch, ref)
            ):
                continue
            self._store.defer(ref, 3 if reply.state == "pending" else 60)

    async def run(self, peer):
        while not peer.closed.is_set():
            self._wake.clear()
            try:
                await self.sweep(peer)
            except (OSError, sqlite3.Error, BufferError, ValueError):
                get_logger(__name__).warning("receipt check deferred")
            if not self._wake.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=5)
