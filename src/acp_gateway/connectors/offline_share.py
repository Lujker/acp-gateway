"""One foreground, one-hop local task session. No relay or dispatcher fallback."""

from __future__ import annotations

import asyncio
import secrets
import socket
from concurrent.futures import Future
from contextlib import asynccontextmanager, suppress
from functools import partial
from time import monotonic

from acp_gateway.adapters.runtime_inventory import wait_for_cleanup
from acp_gateway.connectors import offline, offline_access, offline_wire
from acp_gateway.connectors.mesh_lan import Discovery, Responder
from acp_gateway.connectors.mesh_lan_protocol import Rate
from acp_gateway.connectors.offline_contact import Contact, validate_port
from acp_gateway.connectors.offline_grant import Grant

# There is one fixed request per connection. Never interpret a lost reply as rejection.
_RECHECK = "No verified result. Use offline remote with show for this ID before any new action."
_CHALLENGE = 16
_WINDOW = 8


def _discovery(contact, links):
    if not links or len(links) > 4 or any(link.network is None for link in links):
        raise ValueError("specify the exact LAN interfaces and subnets")
    return Discovery(
        links, {contact.peer: contact.pair}, {contact.peer} if contact.server else set()
    )


async def _close(writer):
    writer.close()
    try:
        async with asyncio.timeout(1):
            await writer.wait_closed()
    except OSError:
        writer.transport.abort()


@asynccontextmanager
async def dial(contact: Contact, links, port):
    validate_port(port)
    if contact.server:
        raise ValueError("an offline listener cannot be used as a client")
    discovery = _discovery(contact, links)
    sock = await discovery.connect(contact.peer, port)
    try:
        reader, writer = await asyncio.open_connection(
            sock=sock,
            server_hostname=sock.getpeername()[0],
            ssl=contact.context,
            ssl_handshake_timeout=2,
            ssl_shutdown_timeout=1,
            limit=256,
        )
    except BaseException:
        sock.close()
        raise
    try:
        contact.identify(writer)
        yield reader, writer
    finally:
        await _close(writer)


async def exchange(contact: Contact, links, port, command, task_id):
    # Reject malformed user input before any discovery traffic.
    offline_wire.request(bytes(_CHALLENGE), command, task_id)
    try:
        async with asyncio.timeout(14), dial(contact, links, port) as (reader, writer):
            nonce = await reader.readexactly(_CHALLENGE)
            packet = offline_wire.request(nonce, command, task_id)
            contact.identify(writer)
            writer.write(packet)
            await writer.drain()
            reply = await reader.readexactly(offline_wire.RESPONSE_SIZE)
            peer = contact.identify(writer)
            return offline_wire.unpack(packet, reply, peer)
    except (OSError, ValueError, asyncio.IncompleteReadError):
        message = (
            _RECHECK.replace("offline remote", "offline agent remote")
            if command.startswith("agent-")
            else _RECHECK
        )
        raise ValueError(message) from None


class _Acceptor:
    """One bounded accept loop per permitted local address."""

    def __init__(self, host, port, listener):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.setblocking(False)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.socket.bind((host, port))
            self.socket.listen(4)
            self.task = asyncio.create_task(listener.accept(self.socket))
        except BaseException:
            self.socket.close()
            raise

    def close(self):
        self.task.cancel()
        self.socket.close()


async def _streams(conn, context):
    """TLS starts only once the TCP source has spent a fresh LAN answer."""
    reader = asyncio.StreamReader(limit=256)
    protocol = asyncio.StreamReaderProtocol(reader)
    loop = asyncio.get_running_loop()
    try:
        # A manually accepted TCP socket can have proto=0. Send the short
        # report and TLS shutdown promptly even on loops that leave Nagle on.
        with suppress(OSError):
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        transport, _ = await loop.connect_accepted_socket(
            lambda: protocol, conn, ssl=context, ssl_handshake_timeout=2, ssl_shutdown_timeout=1
        )
    except BaseException:
        conn.close()
        raise
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


def _enqueue(loop, grant, writer, packet, until, result, *, label=None):
    """Worker owns the generation lease. Only the event loop touches the writer."""
    frame = (
        offline_wire.response(packet, result)
        if label is None
        else offline_access.response(packet, result, label, grant, now=offline.now())
    )
    sent = Future()

    def submit():
        if not sent.set_running_or_notify_cancel():
            return
        try:
            if grant.live() and monotonic() < until:
                writer.write(frame)
        except Exception as exc:
            sent.set_exception(exc)
        else:
            sent.set_result(None)

    loop.call_soon_threadsafe(submit)
    try:
        sent.result(timeout=max(0, until - monotonic()))
    except TimeoutError:
        # Either cancel the pending callback or wait for an in-progress
        # synchronous write. No callback may write after releasing the lease.
        if not sent.cancel():
            sent.result()
        raise


class _Listener:
    def __init__(self, grant: Grant, links, port):
        validate_port(port)
        self.grant = grant
        self.label = secrets.token_bytes(offline_access.LABEL_SIZE)
        self.port = port
        self.current = None
        self.serial = asyncio.Lock()
        self.budget = Rate(8)
        self.acceptors = set()
        self.lan = Responder(_discovery(grant.contact, links), port, self.listen, grant.live)

    async def listen(self, host):
        acceptor = _Acceptor(host, self.port, self)
        self.acceptors.add(acceptor.task)
        acceptor.task.add_done_callback(self.acceptors.discard)
        return acceptor

    async def accept(self, sock):
        loop = asyncio.get_running_loop()
        budget = Rate(24)
        while self.grant.live():
            try:
                conn, addr = await loop.sock_accept(sock)
            except OSError:
                if sock.fileno() < 0:
                    return
                await asyncio.sleep(0.1)
                continue
            if not budget.take(monotonic()):
                conn.close()
                await asyncio.sleep(0.05)
                continue
            # Reserve the single slot *before* TLS or allocating a stream.
            if self.current is not None or not self.grant.live():
                conn.close()
                continue
            self.current = asyncio.create_task(self.incoming(conn, addr[0]))

    async def wait_closed(self):
        while self.grant.live():
            await asyncio.sleep(0.5)
            if self.current is None:
                async with self.serial:
                    await asyncio.to_thread(self.grant.refresh)

    async def _work(self, action):
        # Do not release the session while a thread still owns the journal.
        async with self.serial:
            worker = asyncio.create_task(asyncio.to_thread(action))
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                self.grant.close()
                # A second link change or shutdown may cancel us again.
                # Preserve the original cancellation and keep the slot until
                # the journal owner actually exits, even if it then raises.
                await wait_for_cleanup(asyncio.gather(worker, return_exceptions=True))
                raise

    async def decide(self, question, *, approve: bool):
        return await self._work(partial(self.grant.decide, question, approve=approve))

    async def incoming(self, conn, remote):
        writer = None
        try:
            if (
                not self.grant.live()
                or not self.lan.admit_from(self.grant.contact.peer, remote, conn.getsockname()[0])
                or not self.budget.take(monotonic())
            ):
                return
            reader, writer = await _streams(conn, self.grant.contact.context)
            version = self.grant.contact.protocol(writer)
            extended = version == offline_access.ALPN
            size = offline_access.REQUEST_SIZE if extended else offline_wire.REQUEST_SIZE
            nonce = secrets.token_bytes(_CHALLENGE)
            until = monotonic() + _WINDOW
            async with asyncio.timeout(3):
                writer.write(nonce)
                await writer.drain()
                packet = await reader.readexactly(size)
            command, task_id = (
                offline_access.parse(nonce, packet, self.label)
                if extended
                else offline_wire.parse(nonce, packet)
            )
            peer = self.grant.contact.identify(writer)
            enqueue = partial(
                _enqueue,
                asyncio.get_running_loop(),
                self.grant,
                writer,
                packet,
                until,
                label=self.label if extended else None,
            )
            await self._work(
                partial(self.grant.perform, peer, command, task_id, until=until, enqueue=enqueue)
            )
            async with asyncio.timeout(1):
                await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError):
            # No exception, path, input or credential is returned to the network.
            pass
        finally:
            self.lan.forget()
            self.current = None
            if writer is None:
                conn.close()
            else:
                await _close(writer)


@asynccontextmanager
async def share(grant: Grant, links, port):
    listener = _Listener(grant, links, port)
    try:
        if not grant.live():
            raise ValueError("offline permission expired or revoked")
        await listener.lan.start()
        if not listener.lan.listening or not grant.live():
            raise ValueError("offline listener unavailable on the selected links")
        yield listener
    finally:
        grant.close()
        current = listener.current
        await listener.lan.close()
        if current:
            # Newly accepted sockets may still be waiting for their first
            # scheduled turn. The closed grant makes them exit before TLS.
            await asyncio.gather(current, return_exceptions=True)
        await asyncio.gather(*listener.acceptors, return_exceptions=True)
        await asyncio.to_thread(grant.persist_reset)
