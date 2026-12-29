"""An anonymous transport check, independent of the control session or any grant."""

import asyncio
import socket
import ssl
from urllib.parse import urlsplit

from websockets.exceptions import InvalidHandshake, InvalidStatus

from acp_gateway.agents.transport import _NoRedirectConnect


async def wss_check(url, *, options=None, connect=_NoRedirectConnect):
    if options is None:
        options = {"ssl": ssl.create_default_context()}
    try:
        connection = await connect(
            url,
            **options,
            proxy=None,
            compression=None,
            open_timeout=5,
            close_timeout=1,
            max_size=4096,
            max_queue=1,
            ping_interval=None,
        )
    except InvalidStatus as exc:
        status = exc.response.status_code
        return status, "auth-required" if status == 401 else "wrong-response"
    await connection.close()
    return 101, "unexpected-accept"


async def measure_route(mesh, index: int, fingerprint: str | None, *, manual=False):
    """Check only the selected WSS transport. No credentials, registration or fallback."""
    from contextlib import AsyncExitStack

    from acp_gateway.agents.errors import AgentError, TLSFingerprintMismatch
    from acp_gateway.connectors.control import _RelayDial, _transport_options
    from acp_gateway.connectors.mesh import MeshRefused, MeshUnavailable

    if not 0 <= index <= len(mesh.routes):
        raise ValueError("choose a path number listed by mesh check")
    try:
        async with asyncio.timeout(22), AsyncExitStack() as stack:
            dial = (
                _RelayDial(mesh, mesh.routes[index - 1], index, stack, probe=True, manual=manual)
                if index
                else None
            )
            options = await _transport_options(urlsplit(mesh.url), fingerprint, dial)
            status, result = await wss_check(mesh.url, options=options)
            if status == 404:
                return status, "wrong-path", None
            if status >= 500:
                return status, "unavailable", None
            return status, result, None
    except MeshRefused:
        return None, "relay-denied", None
    except MeshUnavailable as exc:
        return None, exc.reason, exc.hop
    except InvalidHandshake:
        return None, "wrong-response", None
    except (OSError, AgentError) as exc:
        # The certificate probe wraps network failures in AgentUnavailable.
        # Report only the category and never the exception or its arguments.
        cause = exc.__cause__ if isinstance(exc, AgentError) and exc.__cause__ else exc
        if isinstance(cause, (TLSFingerprintMismatch, ssl.SSLCertVerificationError)):
            return None, "certificate", None
        if isinstance(cause, ssl.SSLError):
            return None, "tls", None
        if isinstance(cause, socket.gaierror):
            return None, "dns", None
        if isinstance(cause, TimeoutError):
            return None, "timeout", None
        return None, "unreachable", None


async def probe_route(mesh, index: int, fingerprint: str | None):
    status, result, _ = await measure_route(mesh, index, fingerprint, manual=True)
    return status, result
