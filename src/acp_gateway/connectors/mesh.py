"""An opt-in relay for one connector's own encrypted dispatcher stream.

Both adjacent nodes pin each other. Each relay independently looks up the
entire path in its local allowlist. No received address is ever dialled.
The inner WSS handshake, bearer credential and ACP stay at the endpoints.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from acp_gateway.agents.errors import AgentUnavailable
from acp_gateway.connectors.addresses import mesh_endpoint
from acp_gateway.connectors.mesh_config import MeshSettings, Route
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.log import get_logger

_HANDSHAKE = 6
_IDLE = 90
_BUFFER = 32 * 1024
_MAX_REQUEST = 2048
_ROUTING = b"ROUTING\n"
_ACCEPTED = b"OK\n"
_DOWN = b"UNAVAILABLE\n"
_DENIED = b"REFUSED\n"


class MeshRefused(ValueError):
    """Identity, TLS or path policy failed. Do not select another path."""


class MeshUnavailable(OSError):
    """A trusted route is absent or at capacity."""


class _LostReply(Exception):
    """The socket closed before a routing decision. No WSS data was sent."""

    def __init__(self, authenticated: bool):
        self.authenticated = authenticated


async def _close(writer: asyncio.StreamWriter):
    writer.close()
    try:
        async with asyncio.timeout(1):
            await writer.wait_closed()
    except (OSError, TimeoutError):
        writer.transport.abort()


async def _copy(reader, writer):
    while True:
        async with asyncio.timeout(_IDLE):
            data = await reader.read(_BUFFER)
            if not data:
                return
            writer.write(data)
            await writer.drain()


async def _pump(incoming, outgoing):
    """Constant-sized buffers, backpressure and symmetric teardown on either EOF."""
    local_reader, local_writer = incoming
    remote_reader, remote_writer = outgoing
    tasks = (
        asyncio.create_task(_copy(local_reader, remote_writer)),
        asyncio.create_task(_copy(remote_reader, local_writer)),
    )
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Signal loss to the WSS endpoint immediately, before it waits for a ping.
        local_writer.close()
        remote_writer.close()


class MeshNetwork:
    """Bound to one launch, one dispatcher and a static set of neighbors."""

    def __init__(
        self,
        settings: MeshSettings,
        identity: MeshIdentity,
        node: str,
        url: str,
        *,
        maintenance=None,
    ):
        self.url = mesh_endpoint(url)
        self.computer_id = node
        node = self.node = settings.local_node(node)
        self.settings = settings
        self.routes = settings.routes(node)
        self.contexts = identity.contexts(node, *settings.neighbors(node))
        self.maintenance = maintenance
        self._active: set[asyncio.Task] = set()
        self._admitting = False
        self._requests = {
            (path[path.index(node) - 1], self._request(path)): path
            for path in settings.paths
            if path[0] != node
        }
        if maintenance is not None and settings.listen:
            maintenance.services.append(self)

    def maintenance_status(self):
        # A relay cannot inspect which agent is busy inside an encrypted stream.
        return {"running_sessions": len(self._active)}

    def _request(self, path):
        # Compare as an opaque byte string. Addresses are read from local settings only.
        return ("ACPGW/1 " + ",".join(path) + " " + self.url + "\n").encode("ascii")

    async def _upstream(self, path):
        index = path.index(self.node)
        if index == len(path) - 1:
            parts = urlsplit(self.url)
            try:
                return await asyncio.open_connection(
                    parts.hostname, parts.port or 443, limit=_BUFFER
                )
            except OSError:
                raise MeshUnavailable("dispatcher is unreachable") from None
        peer = path[index + 1]
        # A relay can restart while its own upstream is opening. Retry this
        # exact hop once within the existing handshake deadline, before any
        # WSS bytes or application data. Never retry a denial or a TLS error.
        try:
            return await self._neighbor(peer, path)
        except _LostReply:
            await asyncio.sleep(0.2)
        try:
            return await self._neighbor(peer, path)
        except _LostReply as exc:
            if exc.authenticated:
                raise MeshUnavailable("mesh neighbor lost its upstream connection") from None
            raise MeshRefused("mesh neighbor authentication incomplete") from None

    async def _neighbor(self, peer, path):
        address = self.settings.peers[peer]
        try:
            reader, writer = await asyncio.open_connection(
                address.host,
                address.port,
                ssl=self.contexts.clients[peer],
                ssl_handshake_timeout=_HANDSHAKE,
                ssl_shutdown_timeout=1,
                limit=_BUFFER,
            )
        except (ssl.SSLError, ConnectionResetError):
            raise MeshRefused("mesh neighbor TLS verification failed") from None
        except OSError:
            raise MeshUnavailable("mesh neighbor is unreachable") from None
        try:
            confirmed = False
            try:
                self.contexts.identify(writer, peer)
                writer.write(self._request(path))
                await writer.drain()
                reply = await reader.readuntil(b"\n")
                if reply == _ROUTING:
                    confirmed = True
                    reply = await reader.readuntil(b"\n")
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    raise MeshRefused("incomplete mesh reply") from None
                raise _LostReply(confirmed) from None
            except ConnectionError:
                raise _LostReply(confirmed) from None
            except (ValueError, OSError, asyncio.LimitOverrunError):
                raise MeshRefused("mesh neighbor authentication failed") from None
            if reply == _DOWN:
                raise MeshUnavailable("mesh route unavailable")
            if not confirmed or reply != _ACCEPTED:
                raise MeshRefused("mesh path or neighbor refused")
            return reader, writer
        except BaseException:
            await _close(writer)
            raise

    async def _serve(self, reader, writer):
        try:
            async with asyncio.timeout(_HANDSHAKE):
                peer = self.contexts.identify(writer)
                message = await reader.readuntil(b"\n")
                path = self._requests.get((peer, message))
                if not path:
                    raise MeshRefused("path not allowed")
                if self.maintenance:
                    self.maintenance.check_admission()
                # Signal mutual authentication and path acceptance separately
                # from upstream readiness. A TLS 1.3 client may see EOF on
                # rejection of its certificate even after its handshake returns.
                writer.write(_ROUTING)
                await writer.drain()
                upstream = await self._upstream(path)
        except (ValueError, asyncio.LimitOverrunError, asyncio.IncompleteReadError):
            writer.write(_DENIED)
            await writer.drain()
            return
        except (AgentUnavailable, OSError, TimeoutError):
            writer.write(_DOWN)
            await writer.drain()
            return
        try:
            async with asyncio.timeout(_HANDSHAKE):
                writer.write(_ACCEPTED)
                await writer.drain()
                # Allow only an initial TLS handshake, even from a pinned neighbor.
                # This early rejection is hygiene. The real trust boundary is the
                # fixed destination plus the dispatcher's own TLS and authorization.
                start = await reader.readexactly(6)
                if start[:3] not in {b"\x16\x03\x01", b"\x16\x03\x03"} or start[5] != 1:
                    return
                upstream[1].write(start)
                await upstream[1].drain()
            await _pump((reader, writer), upstream)
        finally:
            await _close(upstream[1])

    async def _incoming(self, reader, writer):
        task = asyncio.current_task()
        try:
            if not self._admitting or len(self._active) >= self.settings.listen.max_connections:
                writer.write(_DOWN)
                await writer.drain()
                return
            self._active.add(task)
            await self._serve(reader, writer)
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            self._active.discard(task)
            await _close(writer)

    @asynccontextmanager
    async def forwarding(self):
        """Only relay while this connector is registered with the dispatcher."""
        listener = self.settings.listen
        if listener is None:
            yield
            return
        if self._admitting or self.contexts.server is None:
            raise MeshRefused("invalid mesh listener state")
        try:
            server = await asyncio.start_server(
                self._incoming,
                listener.host,
                listener.port,
                ssl=self.contexts.server,
                ssl_handshake_timeout=_HANDSHAKE,
                ssl_shutdown_timeout=1,
                limit=_MAX_REQUEST,
                backlog=listener.max_connections,
                start_serving=False,
            )
        except OSError:
            raise MeshRefused("cannot bind the configured mesh listener") from None
        self._admitting = True
        try:
            await server.start_serving()
            get_logger(__name__).info("mesh forwarding active", computer_id=self.node)
            yield
        finally:
            self._admitting = False
            server.close()
            tasks = tuple(self._active)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await server.wait_closed()

    @asynccontextmanager
    async def socket(self, path: Route):
        """Give asyncio and websockets a connected socket, retaining TLS end to end."""
        if path not in self.routes:
            raise MeshRefused("unknown mesh route")
        try:
            async with asyncio.timeout(_HANDSHAKE):
                remote = await self._upstream(path)
        except TimeoutError:
            raise MeshUnavailable("mesh setup timed out") from None

        try:
            with contextlib.ExitStack() as stack:
                first, second = socket.socketpair()
                stack.callback(first.close)
                stack.callback(second.close)
                first.setblocking(False)
                second.setblocking(False)
                local = await asyncio.open_connection(sock=second, limit=_BUFFER)
                task = asyncio.create_task(_pump(local, remote))
                try:
                    yield first
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    await _close(local[1])
        finally:
            await _close(remote[1])
