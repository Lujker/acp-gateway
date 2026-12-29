"""One low-priority upload in flight, bound to one negotiated control session."""

import asyncio
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from functools import partial

from acp_gateway.connectors import offline
from acp_gateway.connectors.offline_publication import RETRY_SECONDS, acknowledge, claim
from acp_gateway.connectors.offline_worker import _version
from acp_gateway.connectors.protocol import ProtocolError
from acp_gateway.log import get_logger


class OfflinePublisher:
    def __init__(self, cfg, launch, credential, maintenance):
        self.cfg, self.launch, self.maintenance = cfg, launch, maintenance
        self.owner = offline.enrollment(launch, credential)
        self.active = False

    def maintenance_status(self):
        return {"pending_requests": int(self.active)}

    def bind(self, hello, url, credential, fingerprint):
        current = replace(
            self.launch,
            computer_id=hello.computer_id,
            dispatcher_url=url,
            tls_fingerprint=fingerprint,
        )
        if (
            hello.role is not None
            or not url.startswith("wss://")
            or offline.enrollment(current, credential) != self.owner
        ):
            raise ProtocolError("offline publisher binding changed")
        return _Session(self)


async def _disk(stopping, operation, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stopping.set()
        await asyncio.gather(task, return_exceptions=True)
        raise


class _Session:
    def __init__(self, publisher):
        self.publisher = publisher
        self.pending = None
        self.warned = False

    def receive(self, ack):
        if self.pending is None:
            return
        frame, _, response = self.pending
        if (
            not response.done()
            and ack.request == frame.request
            and ack.epoch == frame.epoch
            and ack.task_id == frame.report.task_id
        ):
            response.set_result(ack)

    def _submit(self, loop, peer, stopping, frame):
        """Enqueue under the journal lease. Never hold it for a network round trip."""
        queued = Future()

        def commit():
            if not queued.set_running_or_notify_cancel():
                return
            admitted = False
            try:
                if (
                    not stopping.is_set()
                    and not peer.closed.is_set()
                    and self.pending is None
                    and peer.outbox.empty()
                    and self.publisher.maintenance.token is None
                    and frame.epoch == peer.epoch
                    and frame.report.updated_at <= offline.now() < frame.until
                ):
                    response = loop.create_future()
                    sent = peer.enqueue(frame)
                    self.pending = frame, sent, response
                    admitted = True
            except (BufferError, ConnectionError):
                queued.set_result(False)
            except Exception as exc:
                queued.set_exception(exc)
            else:
                queued.set_result(admitted)

        loop.call_soon_threadsafe(commit)
        try:
            return queued.result(timeout=2)
        except TimeoutError:
            if queued.cancel():
                return False
            return queued.result()

    async def poll(self, peer):
        service = self.publisher
        if (
            service.active
            or service.maintenance.token is not None
            or peer.closed.is_set()
            or not peer.outbox.empty()
        ):
            return False
        service.active = True
        stopping = threading.Event()
        try:
            submit = partial(self._submit, asyncio.get_running_loop(), peer, stopping)
            await _disk(
                stopping, claim, service.cfg, service.owner, peer.epoch, stopping, submit=submit
            )
            self.warned = False
            if self.pending is None:
                return False
            _, sent, response = self.pending
            async with asyncio.timeout(10):
                await sent
                ack = await response
            return await _disk(stopping, acknowledge, service.cfg, service.owner, ack)
        except (ValueError, OSError, BufferError):
            if not self.warned:
                get_logger(__name__).warning("offline delivery unconfirmed, check offline delivery")
                self.warned = True
            return False
        finally:
            stopping.set()
            if self.pending is not None:
                for future in self.pending[1:]:
                    if not future.done():
                        future.cancel()
                    elif not future.cancelled():
                        future.exception()
                self.pending = None
            service.active = False

    async def run(self, peer):
        # Poll metadata only. An unchanged file still gets a periodic scan
        # after a lost ACK, coarse mtime or a busy journal.
        path = self.publisher.cfg.settings.resolved_data_dir() / "offline" / "tasks.db"
        last, refresh = None, 0.0
        while not peer.closed.is_set():
            try:
                version = await asyncio.to_thread(_version, path)
            except OSError:
                version = None
            if (
                version
                and self.publisher.maintenance.token is None
                and peer.outbox.empty()
                and (version != last or time.monotonic() >= refresh)
            ):
                if await self.poll(peer):
                    last = None
                    await asyncio.sleep(0.5)
                    continue
                last = version
                refresh = time.monotonic() + (3 if self.warned else RETRY_SECONDS)
            await asyncio.sleep(2)
