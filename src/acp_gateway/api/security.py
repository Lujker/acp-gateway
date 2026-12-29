"""Reject untrusted hosts, credentials and oversized bodies before JSON parsing."""

import secrets
from urllib.parse import urlsplit

from starlette.responses import JSONResponse, Response

from acp_gateway.config import is_loopback_host


def _direct_local_request(scope, parts) -> bool:
    # Delegation is local even when a proxy rewrites Host to localhost.
    peer = scope.get("client")
    if not peer or not is_loopback_host(peer[0]):
        return False
    headers = [name.lower() for name, _ in scope["headers"]]
    if headers.count(b"host") != 1 or headers.count(b"authorization") != 1:
        return False
    if any(h in {b"origin", b"forwarded"} or h.startswith(b"x-forwarded-") for h in headers):
        return False
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if parts.port is not None:
        host += f":{parts.port}"
    return dict(scope["headers"])[b"host"].lower() == host.encode("ascii")


def body_limit(max_prompt_length: int) -> int:
    # JSON may escape every character as \uXXXX, or a surrogate pair (12 bytes).
    return 12 * max_prompt_length + 8192


class OwnerAccess:
    def __init__(
        self,
        app,
        *,
        token: str,
        max_body_bytes: int,
        mcp_app=None,
        startup_hold=None,
        client_app=None,
        dispatcher_run=None,
    ) -> None:
        self.app = app
        self._token = f"Bearer {token}".encode()
        self._limit = max_body_bytes
        self._mcp_app = mcp_app
        self._client_app = client_app
        self._startup_hold = startup_hold
        self._dispatcher_run = dispatcher_run

    async def __call__(self, scope, receive, send) -> None:
        pending = self._startup_hold is not None and not self._startup_hold.ready
        if pending and scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if self._mcp_app is not None and (
            scope.get("path") == "/mcp" or scope.get("path", "").startswith("/mcp/")
        ):
            if pending and scope["type"] == "http":
                await self._reject(scope, receive, send, 503, "gateway awaiting activation")
                return
            await self._mcp_app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # No WebSocket routes exist; refuse them rather than skip the checks below.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        try:
            parts = urlsplit("http://" + headers.get(b"host", b"").decode("ascii"))
            valid_host = (
                parts.hostname is not None
                and is_loopback_host(parts.hostname)
                and parts.username is None
                and not parts.path
                and not parts.query
                and not parts.fragment
                and (parts.port is None or 1 <= parts.port <= 65535)
            )
        except (ValueError, UnicodeError):
            valid_host = False
        if not valid_host:
            await self._reject(scope, receive, send, 400, "a loopback Host header is required")
            return
        path = scope["path"]
        client = self._client_app is not None and (path == "/api/v1" or path.startswith("/api/v1/"))
        delegation = path == "/client-sessions" or path.startswith("/client-sessions/")
        authorization = headers.get(b"authorization", b"")
        # A standby proof can only obtain a signed reply. Never delegate it
        # to an owner, device, MCP, WebView or other application route.
        if self._dispatcher_run and path == "/standby/check":
            if not _direct_local_request(scope, parts):
                await self._reject(scope, receive, send, 403, "direct local connection required")
            elif scope["method"] != "POST" or scope.get("query_string", b""):
                await self._reject(scope, receive, send, 400, "invalid standby request")
            elif headers.get(b"content-length", b"0") != b"0" or b"transfer-encoding" in headers:
                await self._reject(scope, receive, send, 413, "no request body allowed")
            elif answer := self._dispatcher_run.confirm(authorization):
                await Response(
                    status_code=204, headers={"Cache-Control": "no-store", "ACP-Standby": answer}
                )(scope, receive, send)
            else:
                await self._reject(scope, receive, send, 401, "standby enrollment declined")
            return
        target = self.app
        if client:
            # Switch the entire ASGI target. A client grant can never authorize
            # a route in the admin application, including unknown/nested paths.
            target = self._client_app
            device = target.state.devices.authenticate(authorization)
            if device is None:
                await self._reject(scope, receive, send, 401, "invalid device credential")
                return
            scope = {**scope, "state": {**scope.get("state", {}), "device": device}}
        elif not secrets.compare_digest(authorization, self._token):
            await self._reject(scope, receive, send, 401, "invalid bearer token")
            return
        if (client or delegation) and not _direct_local_request(scope, parts):
            await self._reject(scope, receive, send, 403, "direct local connection required")
            return
        if client and len(scope.get("query_string", b"")) > 2048:
            await self._reject(scope, receive, send, 414, "query too long")
            return
        if pending and (
            self._startup_hold.failed
            or scope["method"] != "GET"
            or scope["path"] not in {"/health", "/maintenance"}
        ):
            await self._reject(scope, receive, send, 503, "gateway awaiting activation")
            return
        limit = min(self._limit, 8192) if client or delegation else self._limit
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > limit:
                await self._reject(scope, receive, send, 413, "request body is too large")
                return
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        async def no_cache(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"cache-control", b"no-store")]
            await send(message)

        await target(scope, replay, no_cache)

    @staticmethod
    async def _reject(scope, receive, send, status, detail):
        headers = {"Cache-Control": "no-store"}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        await JSONResponse({"detail": detail}, status_code=status, headers=headers)(
            scope, receive, send
        )
