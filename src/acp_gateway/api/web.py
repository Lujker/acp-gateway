"""Dedicated loopback ingress for a single HTTPS origin. Never mount the owner app."""

from __future__ import annotations

import asyncio
import contextlib
import re
import socket
from contextlib import asynccontextmanager
from importlib.resources import files

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.datastructures import Headers

from acp_gateway.api.clients import DeviceInfo, GrantRequest, Source, WebPermission
from acp_gateway.api.web_actions import install_actions
from acp_gateway.core.errors import PolicyDenied
from acp_gateway.core.web_access import PAIR_SECONDS, WebPairings

_SESSION = "__Host-acpgw"
_CLAIM = "__Host-acpgw-claim"
_COOKIE_FLAGS = {"path": "/", "secure": True, "httponly": True, "samesite": "strict"}
_CREDENTIAL_RE = r"[A-Za-z0-9_-]{43}"
_PAIR = "/client-sessions/pair"
_SECURITY = {
    "cache-control": "no-store",
    "x-acp-web": "1",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "cross-origin-resource-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


class WebGrant(GrantRequest):
    channels: list[Source] = Field(default_factory=lambda: ["web"], min_length=1, max_length=4)
    permissions: list[WebPermission] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def _rights(self):
        if "control" in self.permissions and ("web" not in self.channels or self.computer is None):
            raise ValueError("web control requires one computer and the web channel")
        if "approve" in self.permissions and not {"results", "control"} <= set(self.permissions):
            raise ValueError("review requires control and results")
        if "handoff" in self.permissions and "approve" not in self.permissions:
            raise ValueError("handoff requires approval permission")
        return self


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ticket: str = Field(pattern=rf"^{_CREDENTIAL_RE}$")


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str = Field(pattern=r"^[0-9]{6}$")


def _owner_routes(owner, pairings, origin):
    @owner.post(_PAIR, status_code=201)
    async def invite(body: WebGrant):
        policy = owner.state.core.policy.settings
        if "approve" in body.permissions and (
            not policy.allow_approvals or "web" not in policy.approver_channels
        ):
            raise HTTPException(403, "web approvals must be explicitly enabled by policy")
        grant = body.model_dump()
        if body.computer is not None:
            try:
                grant["computer"] = owner.state.core.addresses.computer(body.computer)
            except ValueError:
                raise HTTPException(422, "unknown computer name") from None
        key, ticket = pairings.invite(grant)
        return {"id": key, "url": f"{origin}/#pair={ticket}", "expires_in": PAIR_SECONDS}

    @owner.post(_PAIR + "/{key}/confirm", response_model=DeviceInfo)
    async def confirm(key: str, body: Confirmation):
        device = pairings.confirm(key, body.code)
        if device is None:
            raise HTTPException(404, "invitation unavailable")
        return device.describe()

    @owner.delete(_PAIR + "/{key}", status_code=204)
    async def cancel(key: str):
        if not pairings.cancel(key):
            raise HTTPException(404, "invitation unavailable")


def _cookie(request: Request, name: str) -> str:
    values = [
        item.strip().partition("=")[2]
        for header in request.headers.getlist("cookie")
        for item in header.split(";")
        if item.strip().partition("=")[0] == name
    ]
    return values[0] if len(values) == 1 and re.fullmatch(_CREDENTIAL_RE, values[0]) else ""


def install_web(owner, reader, origin: str):
    pairings = WebPairings(owner.state.client_devices)
    _owner_routes(owner, pairings, origin)
    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    # Resolve a fixed set of resources at startup, with no user-controlled filesystem paths.
    def asset(name, mime):
        content = files("acp_gateway.webui").joinpath(name).read_bytes()

        async def serve():
            return Response(content, media_type=mime)

        return serve

    for path, mime in (
        ("/", "text/html"),
        ("/app.js", "text/javascript"),
        ("/app.css", "text/css"),
        ("/mark.svg", "image/svg+xml"),
    ):
        web.add_api_route(
            path, asset(path[1:] or "index.html", mime), methods=["GET"], include_in_schema=False
        )

    @web.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    @web.post("/pair/claim")
    async def claim(request: Request, body: Claim):
        if pairings.session(_cookie(request, _SESSION)):
            raise HTTPException(409, "log out before pairing again")
        match = pairings.claim(body.ticket)
        if not match:
            raise HTTPException(404, "invitation unavailable")
        proof, code, grant = match
        response = JSONResponse({"code": code, "grant": grant})
        response.set_cookie(_CLAIM, proof, max_age=PAIR_SECONDS, **_COOKIE_FLAGS)
        return response

    @web.post("/pair/finish")
    async def finish(request: Request):
        try:
            result = pairings.finish(_cookie(request, _CLAIM))
        except PolicyDenied:
            raise HTTPException(401, "invitation unavailable") from None
        if result is None:
            return JSONResponse({"pending": True}, status_code=202)
        _, cookie = result
        response = JSONResponse({"paired": True})
        response.delete_cookie(_CLAIM, **_COOKIE_FLAGS)
        response.set_cookie(_SESSION, cookie, **_COOKIE_FLAGS)
        return response

    @web.post("/logout")
    async def logout(request: Request):
        pairings.devices.revoke(request.state.device.id)
        response = Response(status_code=204)
        response.delete_cookie(_SESSION, **_COOKIE_FLAGS)
        response.delete_cookie(_CLAIM, **_COOKIE_FLAGS)
        return response

    install_actions(web, owner, pairings.devices)
    return WebBoundary(origin, pairings, web, reader)


class WebBoundary:
    """Enforce browser isolation and small bodies before FastAPI parses untrusted data."""

    def __init__(self, origin, pairings, web, reader):
        self.origin = origin
        self.host = origin.removeprefix("https://")
        self.pairings, self.web, self.reader = pairings, web, reader

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.web(scope, receive, send)
            return

        async def secured(message):
            if message["type"] == "http.response.start":
                existing = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.decode("latin1").lower() not in _SECURITY
                ]
                message["headers"] = existing + [
                    (k.encode(), v.encode()) for k, v in _SECURITY.items()
                ]
            await send(message)

        async def reject(status):
            await JSONResponse({"detail": "request refused"}, status_code=status)(
                scope, receive, secured
            )

        method, path = scope["method"], scope["path"]
        headers = Headers(scope=scope)
        origin = headers.getlist("origin")
        if (
            headers.getlist("host") != [self.host]
            or "authorization" in headers
            or (origin and origin != [self.origin])
            or (
                path != "/"
                and headers.getlist("sec-fetch-site") not in ([], ["none"], ["same-origin"])
            )
        ):
            return await reject(403)
        if method not in {"GET", "POST"}:
            return await reject(405)
        if method == "POST":
            if origin != [self.origin] or headers.getlist("x-acp-client") != ["1"]:
                return await reject(403)
            if headers.getlist("content-type") != ["application/json"]:
                return await reject(415)
        query = scope.get("query_string", b"")
        if query and (method != "GET" or path != "/api/v1/tasks"):
            return await reject(400)
        if len(query) > 2048:
            return await reject(414)
        public = (method == "GET" and path in {"/", "/app.css", "/app.js", "/mark.svg"}) or (
            method == "POST" and path in {"/pair/claim", "/pair/finish"}
        )
        device = None
        if not public:
            device = self.pairings.session(_cookie(Request(scope), _SESSION))
            if device is None:
                return await reject(401)
            # A different tab can re-pair this browser under a different grant. Never
            # let the original tab write as the replacement or display its responses.
            binding = headers.getlist("x-acp-device")
            if (binding or (method == "POST" and path.startswith("/control/v1/"))) and binding != [
                device.id
            ]:
                return await reject(401)
            scope = {**scope, "state": {**scope.get("state", {}), "device": device}}

        limit = 32768 if path.startswith("/control/v1/") else 8192
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body.extend(message.get("body", b""))
                    if len(body) > limit or (method == "GET" and body):
                        return await reject(413)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            return await reject(408)
        if device and not self.pairings.devices.live(device):
            return await reject(401)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        # Only the existing versioned, read-only client is reachable through this gate.
        target = self.reader if path.startswith("/api/v1/") and method == "GET" else self.web
        await target(scope, replay, secured)


class _WebServer(uvicorn.Server):
    def capture_signals(self):
        # The main Uvicorn server is the sole process signal handler.
        return contextlib.nullcontext()


@asynccontextmanager
async def listen_web(app, port: int):
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        proxy_headers=False,
        server_header=False,
        access_log=False,
        lifespan="off",
        ws="none",
        limit_concurrency=128,
        timeout_graceful_shutdown=5,
    )
    server = _WebServer(config)
    # Bind before starting the background task. A collision is a startup error,
    # never let the embedded server call sys.exit or take over another listener.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))
        listener.setblocking(False)
        runner = asyncio.create_task(server.serve(sockets=[listener]), name="web-ingress")
        try:
            while not server.started:
                if runner.done():
                    await runner
                    raise RuntimeError("web listener failed to start")
                await asyncio.sleep(0.01)
            yield
        finally:
            app.pairings.close()
            server.should_exit = True
            await runner
