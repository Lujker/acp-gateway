"""An opt-in relay for one connector's own encrypted dispatcher stream.

Both adjacent nodes pin each other. Each relay independently looks up the
entire path in its local allowlist. A dynamic peer can only be reached at
the authenticated packet source on an approved link and locally set port.
The inner WSS handshake, bearer credential and ACP stay at the endpoints.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from contextlib import asynccontextmanager
from time import monotonic
from urllib.parse import urlsplit

from acp_gateway.agents.errors import AgentUnavailable
from acp_gateway.connectors.addresses import mesh_endpoint
from acp_gateway.connectors.mesh_config import LanListener, LanPeer, MeshSettings, Route
from acp_gateway.connectors.mesh_health import ProbeHistory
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


class LocalGroupInactive(MeshRefused):
    """This process cannot use its own opt-in group. No remote rejection is implied."""


class MeshUnavailable(OSError):
    """A trusted route is absent or at capacity."""

    def __init__(self, message="mesh route unavailable", *, reason="relay-down", hop=None):
        super().__init__(message)
        self.reason, self.hop = reason, hop


_REASONS = {
    "relay-busy": b"BUSY",
    "exit-down": b"EXIT",
    "peer-down": b"PEER",
    "probe-unsupported": b"LEGACY",
}


def _failure(reason, hop):
    # Keep the first line byte-for-byte compatible. The optional second
    # line explains a refusal to forward and can never authorize a path.
    if reason not in _REASONS or hop is None:
        return _DOWN
    return _DOWN + b"ACPGW/1 " + _REASONS[reason] + b" " + str(hop).encode("ascii") + b"\n"


async def _explain(reader, path, next_hop, confirmed):
    try:
        async with asyncio.timeout(0.12):
            extra = await reader.readuntil(b"\n")
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return MeshUnavailable()
    if not confirmed:
        # A listener can be full before reading the requested path. Its local
        # marker 0 denotes only that immediate neighbor.
        if extra == _failure("relay-busy", 0)[len(_DOWN) :]:
            return MeshUnavailable(reason="relay-busy", hop=next_hop)
        return MeshUnavailable()
    for pos in range(next_hop, len(path)):
        for reason in _REASONS:
            if reason == "exit-down" and pos != len(path) - 1:
                continue
            if reason == "peer-down" and pos == next_hop:
                continue
            if extra == _failure(reason, pos)[len(_DOWN) :]:
                return MeshUnavailable(reason=reason, hop=pos)
    return MeshUnavailable()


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


async def _watch_permissions(pairs):
    from acp_gateway.connectors.mesh_group_lan import CHECK_INTERVAL, holding

    while True:
        delay = CHECK_INTERVAL
        for pair in pairs:
            if not pair.current():
                if not holding(pair):
                    return
                delay = min(delay, 0.02)
        await asyncio.sleep(delay)


async def _pump(incoming, outgoing, *, pairs=()):
    """Constant-sized buffers, backpressure and symmetric teardown on either EOF."""
    local_reader, local_writer = incoming
    remote_reader, remote_writer = outgoing
    tasks = (
        asyncio.create_task(_copy(local_reader, remote_writer)),
        asyncio.create_task(_copy(remote_reader, local_writer)),
    )
    if pairs:
        tasks += (asyncio.create_task(_watch_permissions(pairs)),)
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
    """Bound to one launch and dispatcher. Authorized neighbors are fixed."""

    def __init__(
        self,
        settings: MeshSettings,
        identity: MeshIdentity,
        node: str,
        url: str,
        *,
        maintenance=None,
        group_source=None,
    ):
        self.url = mesh_endpoint(url)
        self.computer_id = node
        node = self.node = settings.local_node(node)
        self.settings = settings
        self.routes = settings.routes(node)
        self._grouped = settings.group_pairs(node)
        self.contexts = identity.contexts(node, *settings.neighbors(node))
        self.discovery = None
        self._responder = None
        if settings.lan_interfaces:
            from acp_gateway.connectors.mesh_lan import Discovery

            if group_source is not None and (
                group_source.launch.dispatcher_url != url or group_source.launch.computer_id != node
            ):
                group_source = None
            self.discovery = Discovery.from_settings(
                settings, identity, node, self.contexts, group_source=group_source
            )
        self.maintenance = maintenance
        self.history = ProbeHistory(adaptive=settings.route_selection == "adaptive")
        self._active: set[asyncio.Task] = set()
        self._probe: asyncio.Task | None = None
        self._admitting = False
        self._requests = {
            (path[path.index(node) - 1], self._request(path)): path
            for path in settings.paths
            if path[0] != node
        }
        if maintenance is not None and settings.listen:
            maintenance.services.append(self)

    def check_groups(self, path):
        """Recheck only this machine's own group permissions on an existing path."""
        if not self._grouped:
            return ()
        idx = path.index(self.node)
        adjacent = path[max(idx - 1, 0) : idx] + path[idx + 1 : idx + 2]
        try:
            return tuple(self.discovery.require(peer) for peer in adjacent if peer in self._grouped)
        except ValueError:
            raise LocalGroupInactive("local discovery group is no longer active") from None

    def maintenance_status(self):
        # A relay cannot inspect which agent is busy inside an encrypted stream.
        return {"running_sessions": len(self._active)}

    def _request(self, path):
        # Compare as an opaque byte string. Requests cannot supply destinations.
        return ("ACPGW/1 " + ",".join(path) + " " + self.url + "\n").encode("ascii")

    async def _upstream(self, path, *, probe=False, manual=False):
        index = path.index(self.node)
        if index == len(path) - 1:
            parts = urlsplit(self.url)
            try:
                return await asyncio.open_connection(
                    parts.hostname, parts.port or 443, limit=_BUFFER
                )
            except OSError:
                raise MeshUnavailable(
                    "dispatcher is unreachable", reason="exit-down", hop=index
                ) from None
        peer = path[index + 1]
        # A relay can restart while its own upstream is opening. Retry this
        # exact hop once within the existing handshake deadline, before any
        # WSS bytes or application data. Never retry a denial or a TLS error.
        try:
            return await self._neighbor(peer, path, probe=probe, manual=manual)
        except _LostReply:
            await asyncio.sleep(0.2)
        try:
            return await self._neighbor(peer, path, probe=probe, manual=manual)
        except _LostReply as exc:
            if exc.authenticated:
                raise MeshUnavailable("mesh neighbor lost its upstream connection") from None
            raise MeshRefused("mesh neighbor authentication incomplete") from None

    async def _neighbor(self, peer, path, *, probe=False, manual=False):
        address = self.settings.peers[peer]
        if probe and not manual and isinstance(address, LanPeer):
            raise MeshUnavailable(reason="probe-unsupported", hop=path.index(peer))
        probes = self.contexts.manual_probes if manual else self.contexts.probes
        options = dict(
            ssl=(probes if probe else self.contexts.clients)[peer],
            ssl_handshake_timeout=_HANDSHAKE,
            ssl_shutdown_timeout=1,
            limit=_BUFFER,
        )
        try:
            if isinstance(address, LanPeer):
                try:
                    sock = await self.discovery.connect(peer, address.port)
                except LocalGroupInactive:
                    raise
                except ValueError:
                    raise MeshRefused("mesh LAN discovery permission unavailable") from None
                try:
                    reader, writer = await asyncio.open_connection(
                        sock=sock, server_hostname=sock.getpeername()[0], **options
                    )
                except BaseException:
                    sock.close()
                    raise
            else:
                reader, writer = await asyncio.open_connection(
                    address.host, address.port, **options
                )
        except (ssl.SSLError, ConnectionResetError):
            raise MeshRefused("mesh neighbor TLS verification failed") from None
        except OSError:
            raise MeshUnavailable(
                "mesh neighbor is unreachable", reason="peer-down", hop=path.index(peer)
            ) from None
        try:
            confirmed = False
            if probe and not self.contexts.probing(writer):
                raise MeshUnavailable(reason="probe-unsupported", hop=path.index(peer))
            try:
                self.contexts.identify(writer, peer, probe=probe)
                if isinstance(address, LanPeer):
                    self.discovery.require(peer)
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
            except LocalGroupInactive:
                raise
            except (ValueError, OSError, asyncio.LimitOverrunError):
                raise MeshRefused("mesh neighbor authentication failed") from None
            if reply == _DOWN:
                raise await _explain(reader, path, path.index(peer), confirmed)
            if not confirmed or reply != _ACCEPTED:
                raise MeshRefused("mesh path or neighbor refused")
            return reader, writer
        except BaseException:
            await _close(writer)
            raise

    async def _serve(self, reader, writer):
        try:
            async with asyncio.timeout(_HANDSHAKE):
                probe = self.contexts.probing(writer)
                peer = self.contexts.identify(writer, probe=probe)
                message = await reader.readuntil(b"\n")
                path = self._requests.get((peer, message))
                if not path:
                    raise MeshRefused("path not allowed")
                if isinstance(self.settings.listen, LanListener):
                    self.discovery.require(peer)
                if self.maintenance:
                    self.maintenance.check_admission()
                # Signal mutual authentication and path acceptance separately
                # from upstream readiness. A TLS 1.3 client may see EOF on
                # rejection of its certificate even after its handshake returns.
                writer.write(_ROUTING)
                await writer.drain()
                upstream = (
                    await self._upstream(
                        path, probe=True, manual=self.contexts.manual_probe(writer)
                    )
                    if probe
                    else await self._upstream(path)
                )
        except asyncio.IncompleteReadError:
            return
        except (ValueError, asyncio.LimitOverrunError):
            self.history.refused_at = monotonic()
            writer.write(_DENIED)
            await writer.drain()
            return
        except AgentUnavailable:
            self.history.busy_at = monotonic()
            writer.write(_failure("relay-busy", 0))
            await writer.drain()
            return
        except MeshUnavailable as exc:
            writer.write(_failure(exc.reason, exc.hop))
            await writer.drain()
            return
        except OSError:
            writer.write(_DOWN)
            await writer.drain()
            return
        try:
            async with asyncio.timeout(_HANDSHAKE):
                try:
                    pairs = self.check_groups(path)
                except MeshRefused:
                    self.history.refused_at = monotonic()
                    writer.write(_DENIED)
                    await writer.drain()
                    return
                writer.write(_ACCEPTED)
                await writer.drain()
                # Allow only an initial TLS handshake, even from a pinned neighbor.
                # This early rejection is hygiene. The real trust boundary is the
                # fixed destination plus the dispatcher's own TLS and authorization.
                start = await reader.readexactly(6)
                if start[:3] not in {b"\x16\x03\x01", b"\x16\x03\x03"} or start[5] != 1:
                    return
                try:
                    self.check_groups(path)
                except MeshRefused:
                    return
                upstream[1].write(start)
                await upstream[1].drain()
            await _pump((reader, writer), upstream, pairs=pairs)
        finally:
            await _close(upstream[1])

    async def _incoming(self, reader, writer):
        task = asyncio.current_task()
        try:
            probe = self.contexts.probing(writer)
            limit = self.settings.listen.max_connections
            if isinstance(self.settings.listen, LanListener):
                try:
                    name = self.contexts.identify(writer, probe=probe)
                except ValueError:
                    return
                if self._responder is None or not self._responder.admit(name, writer):
                    writer.write(_DENIED)
                    await writer.drain()
                    return
            if (
                self._admitting
                and not probe
                and len(self._active) >= limit
                and self._probe in self._active
            ):
                # Only a mutually authenticated worker may take a probe's slot.
                # This exchange is synchronous. Other workers are never evicted.
                try:
                    self.contexts.identify(writer)
                except ValueError:
                    return
                self._active.remove(self._probe)
                self._probe.cancel()
            if (
                not self._admitting
                or len(self._active) >= limit
                or (probe and self._probe is not None)
            ):
                self.history.busy_at = monotonic()
                writer.write(_failure("relay-busy", 0))
                await writer.drain()
                return
            self._active.add(task)
            if probe:
                self._probe = task
            await self._serve(reader, writer)
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            if self._responder is not None:
                self._responder.forget()
            self._active.discard(task)
            if self._probe is task:
                self._probe = None
            await _close(writer)

    async def _listen(self, host):
        listener = self.settings.listen
        server = await asyncio.start_server(
            self._incoming,
            host,
            listener.port,
            ssl=self.contexts.server,
            ssl_handshake_timeout=_HANDSHAKE,
            ssl_shutdown_timeout=1,
            limit=_MAX_REQUEST,
            backlog=listener.max_connections,
            start_serving=False,
        )
        try:
            await server.start_serving()
            return server
        except BaseException:
            server.close()
            raise

    def _ready(self):
        return self._admitting and (self.maintenance is None or self.maintenance.token is None)

    @asynccontextmanager
    async def forwarding(self):
        """Only relay while this connector is registered with the dispatcher."""
        listener = self.settings.listen
        if listener is None:
            yield
            return
        if self._admitting or self.contexts.server is None:
            raise MeshRefused("invalid mesh listener state")
        server = None
        self._admitting = True
        try:
            if isinstance(listener, LanListener):
                from acp_gateway.connectors.mesh_lan import Responder

                self._responder = Responder(
                    self.discovery, listener.port, self._listen, self._ready
                )
                await self._responder.start()
            else:
                try:
                    server = await self._listen(listener.host)
                except OSError:
                    raise MeshRefused("cannot bind the configured mesh listener") from None
            if self._responder is None or self._responder.listening:
                get_logger(__name__).info("mesh forwarding active", computer_id=self.node)
            yield
        finally:
            self._admitting = False
            if self._responder is not None:
                await self._responder.close()
                self._responder = None
            if server is not None:
                server.close()
            tasks = self._active.copy()
            if self._probe is not None:
                tasks.add(self._probe)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if server is not None:
                await server.wait_closed()

    @asynccontextmanager
    async def socket(self, path: Route, *, probe=False, manual=False):
        """Give asyncio and websockets a connected socket, retaining TLS end to end."""
        if path not in self.routes:
            raise MeshRefused("unknown mesh route")
        try:
            async with asyncio.timeout(_HANDSHAKE):
                remote = (
                    await self._upstream(path, probe=True, manual=manual)
                    if probe
                    else await self._upstream(path)
                )
        except TimeoutError:
            raise MeshUnavailable("mesh setup timed out") from None

        try:
            pairs = self.check_groups(path)
            with contextlib.ExitStack() as stack:
                first, second = socket.socketpair()
                stack.callback(first.close)
                stack.callback(second.close)
                first.setblocking(False)
                second.setblocking(False)
                local = await asyncio.open_connection(sock=second, limit=_BUFFER)
                task = asyncio.create_task(_pump(local, remote, pairs=pairs))
                try:
                    yield first
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    await _close(local[1])
        finally:
            await _close(remote[1])
