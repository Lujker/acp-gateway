"""One low-priority upload in flight, bound to one negotiated control session."""

import asyncio
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from functools import partial

from acp_gateway.adapters.runtime_inventory import wait_for_cleanup
from acp_gateway.connectors import offline
from acp_gateway.connectors.offline_publication import RETRY_SECONDS, acknowledge, claim
from acp_gateway.connectors.offline_storage import persist_reset
from acp_gateway.connectors.offline_worker import _version
from acp_gateway.connectors.protocol import OfflineAgentAck, OfflineAgentReport, ProtocolError
from acp_gateway.log import get_logger


class OfflinePublisher:
    def __init__(self, cfg, launch, credential, maintenance):
        self.cfg, self.launch, self.maintenance = cfg, launch, maintenance
        self.owner = offline.enrollment(launch, credential)
        self.reports = cfg.settings.connector.publish_offline_results
        self.checks = cfg.settings.connector.publish_offline_agent_results
        self.active = False
        self.reset = None

    async def flush_reset(self, stopping):
        # The next WSS session may have a different _Session but shares this
        # publisher. Do not retry a report until any observed reset is durable.
        if self.reset is not None:
            data = self.cfg.settings.resolved_data_dir()
            await _disk(stopping, persist_reset, data, self.reset)
            self.reset = None

    def maintenance_status(self):
        return {"pending_requests": int(self.active)}

    def bind(self, hello, url, credential, fingerprint, *, reports=True, checks=False):
        current = replace(
            self.launch,
            computer_id=hello.computer_id,
            dispatcher_url=url,
            tls_fingerprint=fingerprint,
        )
        if (
            hello.role is not None
            or not (reports or checks)
            or (reports and not self.reports)
            or (checks and not self.checks)
            or not url.startswith("wss://")
            or offline.enrollment(current, credential) != self.owner
        ):
            raise ProtocolError("offline publisher binding changed")
        return _Session(self, reports=reports, checks=checks)


async def _disk(stopping, operation, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stopping.set()
        # Disconnect and shutdown can both cancel the poll. The disk
        # operation must finish before the next session or maintenance.
        await wait_for_cleanup(asyncio.gather(task, return_exceptions=True))
        raise


class _Session:
    def __init__(self, publisher, *, reports, checks):
        self.publisher = publisher
        self.reports, self.checks = reports, checks
        self.agent_first = False
        self.pending = None
        self.warned = False

    def receive(self, ack):
        agent = isinstance(ack, OfflineAgentAck)
        if not (self.checks if agent else self.reports):
            raise ProtocolError("unnegotiated offline acknowledgment")
        if self.pending is None:
            return
        frame, _, response, _ = self.pending
        if (
            not response.done()
            and agent == isinstance(frame, OfflineAgentReport)
            and ack.request == frame.request
            and ack.epoch == frame.epoch
            and ack.task_id == frame.report.task_id
        ):
            response.set_result(ack)

    def _submit(self, loop, peer, stopping, frame, budget):
        """Enqueue under the journal lease. Never hold it for a network round trip."""
        queued = Future()

        def commit():
            if not queued.set_running_or_notify_cancel():
                return
            admitted = False
            try:
                if (
                    not stopping.is_set()
                    and (self.checks if isinstance(frame, OfflineAgentReport) else self.reports)
                    and not peer.closed.is_set()
                    and self.pending is None
                    and peer.outbox.empty()
                    and self.publisher.maintenance.token is None
                    and frame.epoch == peer.epoch
                    and budget.live()
                    and frame.report.updated_at <= offline.now() < frame.until
                ):
                    response = loop.create_future()
                    sent = peer.enqueue(frame, offline_budget=budget)
                    self.pending = frame, sent, response, budget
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
            await service.flush_reset(stopping)
            submit = partial(self._submit, asyncio.get_running_loop(), peer, stopping)
            # Alternate priority across the two independent opt-ins. One in flight total.
            order = (self.agent_first, not self.agent_first)
            self.agent_first = not self.agent_first
            for agent in order:
                if not (self.checks if agent else self.reports):
                    continue
                pick = partial(claim, agent=True) if agent else claim
                await _disk(
                    stopping, pick, service.cfg, service.owner, peer.epoch, stopping, submit=submit
                )
                if self.pending is not None:
                    break
            self.warned = False
            if self.pending is None:
                return False
            _, sent, response, _ = self.pending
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
                _, sent, response, budget = self.pending
                if budget.reset.is_set():
                    service.reset = budget
                for future in (sent, response):
                    if not future.done():
                        future.cancel()
                    elif not future.cancelled():
                        future.exception()
                self.pending = None
            try:
                await service.flush_reset(stopping)
            except (OSError, ValueError):
                if not self.warned:
                    get_logger(__name__).warning("offline delivery blocked pending clock check")
                    self.warned = True
            finally:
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
