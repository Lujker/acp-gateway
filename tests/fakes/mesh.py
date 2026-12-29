"""Temporary TLS machine identities and in-process neighbors on loopback."""

import asyncio
import os
import socket
import ssl
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import patch

from acp_gateway.connectors.mesh import MeshNetwork
from acp_gateway.connectors.mesh_config import MeshSettings
from acp_gateway.connectors.mesh_identity import MeshIdentity
from fakes.certs import make_cert


@asynccontextmanager
async def relay_ports(*nodes):
    """Keep test ports bound across dispatcher, agent and relay startup.

    Only intercept the first bind of each reserved address on this test loop.
    The real asyncio server takes ownership of that socket. A relay restart
    must rebind normally, and all TLS, accept and teardown paths stay real.
    """
    loop = asyncio.get_running_loop()
    create = loop.create_server
    pending = {}
    ports = {}

    async def create_server(protocol_factory, host=None, port=None, **options):
        if host != "127.0.0.1" or port not in pending:
            return await create(protocol_factory, host, port, **options)
        sock = pending[port]
        if os.name == "posix":
            # Match asyncio's normal Unix listener behaviour across TIME_WAIT.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server = await create(protocol_factory, sock=sock, **options)
        del pending[port]
        return server

    try:
        for node in nodes:
            sock = socket.socket()
            try:
                sock.bind(("127.0.0.1", 0))
            except OSError:
                sock.close()
                raise
            ports[node] = sock.getsockname()[1]
            pending[ports[node]] = sock
        with patch.object(loop, "create_server", create_server):
            yield ports
    finally:
        for sock in pending.values():
            sock.close()


class Identities:
    def __init__(self, base, paths):
        nodes = {n for path in paths for n in path}
        self.stores = {n: MeshIdentity(base / n) for n in sorted(nodes)}
        public = {n: store.initialize(n) for n, store in self.stores.items()}
        adjacent = set()
        for path in paths:
            for index in range(1, len(path)):
                a, b = path[index - 1], path[index]
                adjacent.update([(a, b), (b, a)])
        for a, b in sorted(adjacent):
            self.stores[a].trust(b, self.stores[b].public_path, public[b].fingerprint)

    def network(self, node, paths, ports, url, *, maintenance=None, limit=8):
        paths = [path for path in paths if node in path]
        listen = None
        peers = {}
        for path in paths:
            index = path.index(node)
            if index:
                listen = {"host": "127.0.0.1", "port": ports[node], "max_connections": limit}
            if index < len(path) - 1:
                neighbor = path[index + 1]
                peers[neighbor] = {"host": "127.0.0.1", "port": ports[neighbor]}
        config = MeshSettings(paths=paths, listen=listen, peers=peers)
        return MeshNetwork(config, self.stores[node], node, url, maintenance=maintenance)

    @asynccontextmanager
    async def path(self, ids, ports, url):
        async with AsyncExitStack() as stack:
            relays = []
            for node in reversed(ids[1:]):
                relay = self.network(node, [ids], ports, url)
                await stack.enter_async_context(relay.forwarding())
                relays.append(relay)
            yield self.network(ids[0], [ids], ports, url), relays


@asynccontextmanager
async def tls_echo(directory):
    cert, key = make_cert(directory, hostname="localhost")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=cert)
    seen = []

    async def echo(reader, writer):
        try:
            data = await reader.readexactly(12)
            seen.append(data)
            writer.write(data)
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(echo, "127.0.0.1", 0, ssl=tls) as srv:
        port = srv.sockets[0].getsockname()[1]
        yield f"wss://127.0.0.1:{port}/connect", client, seen
