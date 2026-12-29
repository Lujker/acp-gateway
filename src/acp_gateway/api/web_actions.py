"""Versioned write contract, mounted only behind the browser session boundary."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from acp_gateway.agents import AgentError
from acp_gateway.api.clients import Agent, JobId
from acp_gateway.channels.web import WebChannel
from acp_gateway.core.errors import (
    GatewayError,
    JobNotFound,
    PolicyDenied,
    RateLimited,
    UnknownAgent,
)
from acp_gateway.log import get_logger

_REQUEST_ID = r"^[0-9a-f]{32}$"
_MAX_OPERATIONS = 256


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=_REQUEST_ID)


class Turn(Action):
    prompt: str = Field(min_length=1, max_length=6000)

    @field_validator("prompt")
    @classmethod
    def _content(cls, value):
        if not value.strip() or "\0" in value:
            raise ValueError("use a non-empty prompt")
        return value


class Launch(Turn):
    agent: Agent


class Review(Action):
    approval_id: str = Field(pattern=r"^[a-f0-9]{24}$")


class Handoff(Review):
    target_id: str = Field(pattern=r"^[a-f0-9]{24}$")
    presence: str = Field(pattern=r"^[a-f0-9]{24}$")


class Decision(Review):
    decision: Literal["allow_once", "reject_once"]


@dataclass
class _Receipt:
    digest: bytes
    code: int = 202
    data: dict | None = None

    def respond(self):
        return JSONResponse(self.data or {"state": "pending"}, status_code=self.code)

    def fail(self, code, detail):
        self.code = code
        self.data = {"detail": detail}


def install_actions(web, owner, devices):
    core = owner.state.core

    def computers():
        dispatcher = getattr(owner.state, "dispatcher", None)
        return dispatcher.status() if dispatcher else []

    channel = WebChannel(core, devices, computers)
    core.add_channel(channel)
    router = APIRouter(prefix="/control/v1")

    def operator(request):
        device = request.state.device
        if not devices.live(device):
            raise HTTPException(401, "session expired")
        try:
            device.limiter.check("requests")
            return channel.touch(device)
        except RateLimited:
            raise HTTPException(429, "device request limit reached") from None
        except PolicyDenied:
            raise HTTPException(403, "control grant required") from None

    async def perform(request, body, run):
        op = operator(request)
        digest = hashlib.sha256(
            (request.url.path + "\n" + body.model_dump_json()).encode()
        ).digest()
        key = body.request_id
        if previous := op.operations.get(key):
            if previous.digest != digest:
                raise HTTPException(409, "request ID already used for a different action")
            return previous.respond()
        # Never evict a live receipt and allow a duplicate work request.
        if len(op.operations) >= _MAX_OPERATIONS:
            raise HTTPException(429, "session operation limit reached")
        op.operations[key] = record = _Receipt(digest)
        try:
            job = await run(op)
            record.code, record.data = 200, {"job_id": job.id, "status": job.status}
        except (UnknownAgent, JobNotFound):
            record.fail(404, "task or agent unavailable")
        except PolicyDenied:
            record.fail(403, "operation not permitted")
        except RateLimited:
            record.fail(429, "rate limit reached")
        except (GatewayError, AgentError):
            record.fail(409, "operation unavailable, refresh the task")
        except asyncio.CancelledError:
            record.fail(409, "outcome unknown, check your tasks")
            raise
        except Exception as exc:
            # Unknown transport outcomes are terminal for this request ID.
            get_logger(__name__).warning("web action outcome unknown", error=type(exc).__name__)
            record.fail(409, "outcome unknown, check your tasks")
        if not devices.live(op.device):
            raise HTTPException(401, "session expired")
        return record.respond()

    @router.get("/agents")
    async def agents(request: Request):
        op = operator(request)
        return {"agents": channel.agents(op), "can_launch": core.policy.settings.allow_new_sessions}

    @router.get("/operations/{request_id}")
    async def receipt(request: Request, request_id: Annotated[str, Path(pattern=_REQUEST_ID)]):
        record = operator(request).operations.get(request_id)
        if record is None:
            raise HTTPException(404, "request not found")
        return record.respond()

    @router.get("/tasks/{job_id}")
    async def inspect(request: Request, job_id: JobId):
        try:
            return channel.inspect(operator(request), job_id)
        except JobNotFound:
            raise HTTPException(404, "task not found") from None

    @router.post("/tasks")
    async def submit(request: Request, body: Launch):
        return await perform(
            request, body, lambda op: channel.launch(op, body.agent, body.prompt, body.request_id)
        )

    @router.post("/tasks/{job_id}/continue")
    async def follow_up(request: Request, job_id: JobId, body: Turn):
        return await perform(request, body, lambda op: channel.follow_up(op, job_id, body.prompt))

    @router.post("/tasks/{job_id}/cancel")
    async def cancel(request: Request, job_id: JobId, body: Action):
        return await perform(request, body, lambda op: channel.cancel(op, job_id))

    @router.post("/tasks/{job_id}/decide")
    async def decide(request: Request, job_id: JobId, body: Decision):
        return await perform(
            request, body, lambda op: channel.decide(op, job_id, body.approval_id, body.decision)
        )

    @router.post("/tasks/{job_id}/handoff")
    async def handoff(request: Request, job_id: JobId, body: Handoff):
        return await perform(
            request,
            body,
            lambda op: channel.handoff(op, job_id, body.approval_id, body.target_id, body.presence),
        )

    @router.post("/tasks/{job_id}/withdraw")
    async def withdraw(request: Request, job_id: JobId, body: Review):
        return await perform(
            request, body, lambda op: channel.withdraw(op, job_id, body.approval_id)
        )

    web.include_router(router)
