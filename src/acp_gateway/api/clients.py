"""Local personal clients use their own bounded, versioned HTTP application."""

from __future__ import annotations

import asyncio
import unicodedata
from datetime import datetime
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from acp_gateway.connectors.addresses import AGENT_REF, COMPUTER_REF
from acp_gateway.connectors.mesh_config import MAX_RELAYS, MAX_ROUTES
from acp_gateway.connectors.mesh_selection import OrderReason
from acp_gateway.connectors.protocol import ProbeResult
from acp_gateway.core.bus import (
    ApprovalRequested,
    ApprovalResolved,
    ApprovalTransferred,
    DeliveryChanged,
    JobFinished,
    JobStarted,
    ResultRecovered,
)
from acp_gateway.core.devices import ClientDevices, Device
from acp_gateway.core.errors import RateLimited
from acp_gateway.log import redact_text
from acp_gateway.storage import JobStatus

Source = Literal["cli", "telegram", "mcp", "web"]
Approver = Literal["cli", "telegram", "web"]
_APPROVERS = frozenset(get_args(Approver))
Permission = Literal["results", "nodes"]
WebPermission = Literal["results", "nodes", "control", "approve", "handoff"]
Delivery = Literal["waiting", "pending", "sending", "delivered", "failed", "unknown"]
Computer = Annotated[str, Field(max_length=253, pattern=rf"^{COMPUTER_REF}$")]
_IDENTIFIER = r"^[A-Za-z0-9_-]{1,64}$"
JobId = Annotated[str, Path(pattern=_IDENTIFIER)]
Agent = Annotated[str, Field(max_length=286, pattern=rf"^{AGENT_REF}$")]


class GrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=64)
    channels: list[Source] = Field(default_factory=lambda: ["cli"], min_length=1, max_length=4)
    computer: Computer | None = None
    permissions: list[Permission] = Field(default_factory=list, max_length=2)
    ttl_minutes: int = Field(default=15, ge=1, le=60)

    @field_validator("name")
    @classmethod
    def clean_name(cls, name):
        if (
            not name.strip()
            or not name.isprintable()
            or any(unicodedata.category(char).startswith("C") for char in name)
        ):
            raise ValueError("use a printable device label")
        return redact_text(name.strip())

    @field_validator("channels", "permissions")
    @classmethod
    def unique(cls, items):
        if len(set(items)) != len(items):
            raise ValueError("duplicate grant item")
        return items


class DeviceInfo(BaseModel):
    id: str
    name: str
    channels: list[Source]
    permissions: list[WebPermission]
    computer: Computer | None
    expires_at: datetime


class IssuedDevice(BaseModel):
    device: DeviceInfo
    token: str


class Devices(BaseModel):
    devices: list[DeviceInfo]


class TaskFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=20, ge=1, le=50)
    before: str | None = Field(default=None, pattern=_IDENTIFIER)
    channel: Source | None = None
    status: JobStatus | None = None
    delivery: Delivery | None = None
    preview: bool = Field(default=False, description="Short saved prompts (results grant required)")
    attention: bool = Field(
        default=False,
        description="Waiting for approval, failed, interrupted or delivery failed/unknown",
    )
    agent: Agent | None = None
    computer: Computer | None = None


class ApprovalWindow(BaseModel):
    channels: list[Approver]
    expires_at: datetime


class TaskInfo(BaseModel):
    id: str
    channel: Source
    agent: str
    status: JobStatus
    delivery: Delivery | None
    needs_approval: bool
    approval_windows: list[ApprovalWindow] | None = None
    preview: str | None = None
    created_at: datetime
    finished_at: datetime | None
    recovered_at: datetime | None = None


class Tasks(BaseModel):
    tasks: list[TaskInfo]
    next_before: str | None


class TaskEvent(BaseModel):
    source: Literal["dispatcher", "approval", "relay", "delivery"]
    kind: Literal[
        "accepted",
        "relay_queued",
        "relay_parked",
        "relay_resumed",
        "approval_requested",
        "approval_handoff",
        "approval_approved",
        "approval_rejected",
        "approval_resolved",
        "approval_unavailable",
        "approval_cancelled",
        "approval_policy_denied",
        "approval_timed_out",
        "turn_completed",
        "turn_cancelled",
        "turn_failed",
        "turn_interrupted",
        "result_saved",
        "result_recovered",
        "delivery_pending",
        "delivery_sending",
        "delivery_delivered",
        "delivery_failed",
        "delivery_unknown",
    ]
    at: datetime | None
    hops: int | None = Field(default=None, ge=0, le=MAX_RELAYS)


class Timeline(BaseModel):
    id: str
    status: JobStatus
    delivery: Delivery | None
    truncated: bool
    events: list[TaskEvent] = Field(max_length=68)


class Result(BaseModel):
    id: str
    status: JobStatus
    prompt: str | None
    answer: str | None
    recovered_at: datetime | None = None


class Neighbor(BaseModel):
    node: str
    certificate: datetime


class PathCheck(BaseModel):
    via: list[str] = Field(max_length=MAX_RELAYS)
    checked_at: datetime
    elapsed_ms: int
    stale: bool
    result: ProbeResult
    hop: int | None


class LinkHealth(BaseModel):
    reported_at: datetime
    stale: bool
    certificate: datetime
    neighbors: list[Neighbor] = Field(max_length=64)
    active: int
    capacity: int
    busy_at: datetime | None
    refused_at: datetime | None
    probes: list[PathCheck] = Field(max_length=MAX_ROUTES + 1)


class NodeLink(BaseModel):
    """Last connector report, in outbound order. A null hop hides its identity."""

    via: list[str | None] | None = Field(max_length=MAX_RELAYS)
    unavailable: int | None = Field(ge=0, le=MAX_ROUTES)
    order_reason: OrderReason | None = None
    since: datetime | None
    latency_ms: int | None
    recovering: bool
    health: LinkHealth | None = None
    last_overflow_at: datetime | None = None


class Node(BaseModel):
    id: str
    name: str
    role: Literal["relay"] | None = None
    status: Literal["online", "offline", "disabled"]
    agents: list[str]
    aliases: list[str]
    link: NodeLink | None = None


class Nodes(BaseModel):
    nodes: list[Node]


class ClientError(BaseModel):
    detail: str


def install_clients(owner_app, core, pairing, allowed_telegram):
    """Only explicit owner IDs that are currently allowlisted may share history."""

    def owner_chats():
        if pairing is None:
            return frozenset()
        try:
            ids = pairing.owner("local")["telegram_ids"]
        except ValueError:
            return frozenset()
        return frozenset(str(i) for i in ids if type(i) is int and i in allowed_telegram)

    devices = ClientDevices(owner_chats)
    owner_app.state.client_devices = devices

    @owner_app.post("/client-sessions", status_code=201, response_model=IssuedDevice)
    async def issue(body: GrantRequest):
        grant = body.model_dump()
        if body.computer is not None:
            try:
                grant["computer"] = core.addresses.computer(body.computer)
            except ValueError:
                raise HTTPException(422, "unknown computer name") from None
        device, token = devices.issue(**grant)
        return {"device": device.describe(), "token": token}

    @owner_app.get("/client-sessions", response_model=Devices)
    async def list_devices():
        return {"devices": [d.describe() for d in devices.list_active()]}

    @owner_app.delete("/client-sessions/{device_id}", status_code=204)
    async def revoke(device_id: Annotated[str, Path(pattern=r"^[a-f0-9]{24}$")]):
        if not devices.revoke(device_id):
            raise HTTPException(404, "device not found")

    app = FastAPI(
        title="ACP Gateway personal client",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.devices = devices
    feed = core.store.task_feed

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "invalid client request"}, status_code=422)

    @app.exception_handler(Exception)
    async def failed(request, exc):
        return JSONResponse({"detail": "client request failed"}, status_code=500)

    router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(_check_request)],
        responses={code: {"model": ClientError} for code in (401, 403, 404, 409, 422, 429, 503)},
    )

    @router.get("/openapi.json", include_in_schema=False)
    async def schema():
        return app.openapi()

    @router.get("/me", response_model=DeviceInfo)
    async def me(request: Request):
        """Return the effective grants of this session without the credential."""
        return request.state.device.describe()

    @router.get("/tasks", response_model=Tasks, response_model_exclude_unset=True)
    async def tasks(request: Request, filters: Annotated[TaskFilter, Query()]):
        """Newest first. Refresh the first page when a cursor is no longer visible."""
        # A miss and a name outside the grant must be indistinguishable.
        if filters.preview:
            _require(request.state.device, "results")
        criteria = filters.model_dump()
        try:
            if filters.agent is not None:
                criteria["agent"] = core.addresses.agent(filters.agent)
            if filters.computer is not None:
                criteria["computer"] = core.addresses.computer(filters.computer)
        except ValueError:
            if filters.before is not None:
                raise HTTPException(404, "invalid cursor, refresh the task list") from None
            return {"tasks": [], "next_before": None}
        try:
            scope = request.state.device.scope
            waiting = core.approvals.windows(scope.allows, channels=_APPROVERS)
            page = feed.page(scope, waiting=frozenset(waiting), **criteria)
            for row in page["tasks"]:
                row["needs_approval"] = row["id"] in waiting
                if row["needs_approval"]:
                    row["approval_windows"] = waiting[row["id"]]
            return page
        except LookupError:
            raise HTTPException(404, "invalid cursor, refresh the task list") from None

    @router.get("/tasks/{job_id}", response_model=TaskInfo, response_model_exclude_unset=True)
    async def task(request: Request, job_id: JobId):
        row = feed.task(request.state.device.scope, job_id)
        if row is None:
            raise HTTPException(404, "task not found")
        waiting = core.approvals.windows(request.state.device.scope.allows, channels=_APPROVERS)
        row["needs_approval"] = job_id in waiting
        if row["needs_approval"]:
            row["approval_windows"] = waiting[job_id]
        return row

    @router.get(
        "/tasks/{job_id}/timeline", response_model=Timeline, response_model_exclude_unset=True
    )
    async def timeline(request: Request, job_id: JobId):
        """Bounded status history. No prompt, output, tool input or actor information."""
        device = request.state.device
        data = feed.timeline(device.scope, job_id, nodes="nodes" in device.permissions)
        if data is None:
            raise HTTPException(404, "task not found")
        return data

    @router.get("/tasks/{job_id}/result", response_model=Result, response_model_exclude_unset=True)
    async def result(request: Request, job_id: JobId):
        """Read a saved turn. Does not resubmit, dispatch or acknowledge it."""
        device = request.state.device
        _require(device, "results")
        row = feed.result(device.scope, job_id)
        if row is None:
            raise HTTPException(404, "task not found")
        if row["status"] == JobStatus.RUNNING:
            raise HTTPException(409, "task still running")
        return row

    @router.get("/nodes", response_model=Nodes, response_model_exclude_unset=True)
    async def nodes(request: Request):
        device = request.state.device
        _require(device, "nodes")
        dispatcher = getattr(owner_app.state, "dispatcher", None)
        rows = dispatcher.status() if dispatcher is not None else []
        visible = [row for row in rows if device.scope.computer in {None, row["computer_id"]}]
        names = {row["computer_id"] for row in visible if row["enabled"]}
        return {"nodes": [_node(row, core.addresses, names) for row in visible]}

    @router.get(
        "/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def events(request: Request):
        """On each refresh event fetch the current snapshot, including after reconnect."""
        device = request.state.device
        if len(device.streams) >= 2:
            raise HTTPException(429, "device stream limit reached")
        return StreamingResponse(
            _events(core.bus, devices, device),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    app.include_router(router)
    return app


_device_auth = HTTPBearer(
    scheme_name="DeviceBearer", description="Local device credential only", auto_error=False
)


async def _check_request(
    request: Request, _header: Annotated[HTTPAuthorizationCredentials | None, Depends(_device_auth)]
):
    # The outer guard validates the credential before reading the bounded body.
    # Recheck after awaits so expiry and revocation also cover slow requests.
    device = getattr(request.state, "device", None)
    if device is None or not request.app.state.devices.live(device):
        raise HTTPException(401, "device session expired")
    try:
        device.limiter.check("requests")
    except RateLimited as exc:
        raise HTTPException(
            429, "device request limit reached", headers={"Retry-After": str(exc.retry_after)}
        ) from None
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise HTTPException(422, "duplicate filter")


def _require(device: Device, permission: Permission):
    if permission not in device.permissions:
        raise HTTPException(403, "device permission required")


def _node(row, addresses, visible):
    enabled = row["enabled"]
    online = enabled and row["connected"]
    result = {
        "id": row["computer_id"],
        "name": redact_text(row["display_name"] or row["computer_id"]),
        "status": ("disabled" if not enabled else "online" if online else "offline"),
        "agents": row["advertised_agents"] if online else [],
        "aliases": addresses.names(row["computer_id"]),
    }
    if enabled:
        if row.get("role") == "relay":
            result["role"] = "relay"
        # A path is diagnostic, never a way to discover IDs outside this grant.
        report = row.get("route")
        result["link"] = {
            "via": [n if n in visible else None for n in report["via"]] if report else None,
            "unavailable": report["unavailable"] if report else None,
            "since": row.get("connected_at" if online else "disconnected_at"),
            "latency_ms": row.get("latency_ms") if online else None,
            "recovering": bool(row.get("parked_streams")),
        }
        link = result["link"]
        if (
            report
            and report.get("order_reason")
            and report["via"]
            and set(report["via"]) <= visible
        ):
            link["order_reason"] = report["order_reason"]
        if row.get("last_overflow_at"):
            link["last_overflow_at"] = row["last_overflow_at"]
        if health := row.get("health"):
            # Only the current path may show unnamed intermediate stations.
            # Do not advertise even the existence of an invisible backup.
            allowed = visible - {row["computer_id"]}
            link["health"] = {
                **{
                    k: health[k]
                    for k in (
                        "reported_at",
                        "stale",
                        "certificate",
                        "active",
                        "capacity",
                        "busy_at",
                        "refused_at",
                    )
                },
                "neighbors": [n for n in health["neighbors"] if n["node"] in allowed],
                "probes": [p for p in health["probes"] if set(p["via"]) <= allowed],
            }
    return result


async def _events(bus, devices: ClientDevices, device: Device):
    # Never serialize bus payloads. Queue only changes relevant to this grant,
    # coalesce bursts, and recover from a disconnect by re-reading the list.
    def relevant(event):
        if isinstance(event, ApprovalResolved) and not event.approver_channels:
            return False
        return isinstance(
            event,
            (
                JobStarted,
                JobFinished,
                DeliveryChanged,
                ResultRecovered,
                ApprovalRequested,
                ApprovalResolved,
                ApprovalTransferred,
            ),
        ) and device.scope.allows(event.conversation)

    if not devices.live(device) or len(device.streams) >= 2:
        return
    with bus.subscribe(relevant, maxsize=8) as stream:
        device.streams.add(stream)
        next_hint = 0.0
        try:
            yield 'event: refresh\ndata: {"reason":"snapshot"}\n\n'
            while devices.live(device):
                timeout = min(10, max(0, device.deadline - devices.clock()))
                try:
                    event = await asyncio.wait_for(stream.get(), timeout)
                except TimeoutError:
                    if devices.live(device):
                        yield ": keepalive\n\n"
                    continue
                if event is None or not devices.live(device):
                    return
                # A burst of job/approval/delivery events needs just one new page.
                # Preserve a trailing hint, wake immediately if access is withdrawn.
                delay = min(next_hint, device.deadline) - devices.clock()
                if delay > 0:
                    try:
                        await asyncio.wait_for(device.revoked.wait(), delay)
                        return
                    except TimeoutError:
                        if not devices.live(device):
                            return
                stream.discard_pending()
                # Two watchers may each refetch a page per hint. At 48 hints/min
                # each, the 120-request budget still covers setup and other reads.
                next_hint = devices.clock() + 1.25
                yield 'event: refresh\ndata: {"reason":"changed"}\n\n'
        finally:
            device.streams.discard(stream)
