"""Human actions for explicitly paired devices. Only the creating grant can write a turn."""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field

from acp_gateway.channels.base import Channel
from acp_gateway.core.devices import Device
from acp_gateway.core.errors import (
    ApprovalNotFound,
    JobNotFound,
    PolicyDenied,
    SelectionChanged,
    UnknownAgent,
)
from acp_gateway.log import redact_text, redact_value
from acp_gateway.storage import Conversation, JobStatus


@dataclass
class Operator:
    device: Device
    last_seen: float
    operations: dict = field(default_factory=dict, repr=False)

    def owns(self, conversation):
        return (
            conversation.channel == "web"
            and conversation.key.startswith(self.device.id + ".")
            and self.device.scope.allows(conversation)
        )


def _decision(approval):
    """Offer allow-once only if the entire requested action can be inspected."""
    request = approval.request
    title = request.title or ""
    kind = request.kind or ""
    raw = redact_value(request.raw_input)
    try:
        shown = json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        shown = ""
    truncated = len(shown) > 8192 or len(title) > 256 or len(kind) > 96 or not shown
    unsafe = any(unicodedata.category(c) in {"Cf", "Cs"} for c in title + kind + shown)
    masked = (
        raw != request.raw_input
        or raw is None
        or title != redact_text(title)
        or truncated
        or not kind
        or kind != redact_text(kind)
        or unsafe
    )
    choices = []
    for option_kind in ("allow_once", "reject_once"):
        options = [opt for opt in request.options if opt.kind == option_kind]
        if len(options) != 1 or (option_kind == "allow_once" and masked):
            continue
        if sum(o.option_id == options[0].option_id for o in request.options) == 1:
            choices.append(option_kind)
    return {
        "id": approval.id,
        "title": "" if unsafe else redact_text(title)[:256],
        "kind": "" if unsafe else redact_text(kind)[:96],
        # Pass the inspected representation verbatim. JS numbers can round large integers.
        "input_text": "" if truncated or unsafe else shown,
        "restricted": masked,
        "choices": choices,
        "expires_at": approval.expires_at,
    }


class WebChannel(Channel):
    name = "web"
    can_approve = True

    def __init__(self, core, devices, computers):
        self.core = core
        self.devices = devices
        self.computers = computers
        self._operators: dict[str, Operator] = {}

    async def start(self, core):
        self.core = core

    async def stop(self):
        self._operators.clear()

    def touch(self, device: Device) -> Operator:
        if "control" not in device.permissions or not self.devices.live(device):
            raise PolicyDenied("control grant required")
        for key, operator in list(self._operators.items()):
            if not self.devices.live(operator.device):
                del self._operators[key]
        now = self.devices.clock()
        op = self._operators.setdefault(device.id, Operator(device, now))
        op.last_seen = now
        return op

    def _active(self):
        for op in self._operators.values():
            if (
                "approve" in op.device.permissions
                and self.devices.clock() - op.last_seen < 45
                and self.devices.live(op.device)
            ):
                yield op

    @property
    def connected(self) -> bool:
        return any(self._active())

    def accepts_approval(self, conversation) -> bool:
        return any(op.owns(conversation) for op in self._active())

    def agents(self, op: Operator) -> list[str]:
        # Intersect the live authenticated advertisement with actual configured profiles.
        computer = op.device.scope.computer
        names = {
            alias
            for row in self.computers()
            if row["computer_id"] == computer and row["enabled"] and row["connected"]
            for alias in row["advertised_agents"]
        }
        return sorted(
            address
            for address, client in self.core.agents.items()
            if client.profile.backend == "connector"
            and client.profile.computer_id == computer
            and client.profile.alias in names
            and address == client.profile.address
        )

    def _owned(self, op, job_id):
        job = self.core.job(job_id)
        if not op.owns(job.conversation):
            raise JobNotFound("task not available to this grant")
        return job

    def _current(self, job):
        return self.core.store.latest_turn(job.session_id) == job.id

    def _pending(self, op, job):
        if "approve" not in op.device.permissions or not self.core.policy.can_approve(self):
            return []
        return [
            item
            for item in self.core.pending_approvals("web")
            if item.job_id == job.id
            and item.conversation == job.conversation
            and op.owns(item.conversation)
        ]

    def inspect(self, op, job_id):
        job = self._owned(op, job_id)
        running = job.status == JobStatus.RUNNING
        return {
            "can_continue": job.status == JobStatus.COMPLETED
            and self._current(job)
            and job.conversation.agent in self.agents(op),
            "can_cancel": running and self.core.policy.settings.allow_cancel,
            "approvals": [_decision(item) for item in self._pending(op, job)],
        }

    def _admit(self, op, agent):
        if not self.devices.live(op.device):
            raise PolicyDenied("expired device")
        if agent not in self.agents(op):
            raise UnknownAgent("agent is outside the grant or offline")

    async def launch(self, op, agent, prompt, request_id):
        address = self.core.resolve_agent(agent)
        self._admit(op, address)
        # One private conversation per explicit launch. Never adopt the active CLI session.
        conversation = Conversation("web", op.device.id + "." + request_id, address)

        def guard():
            self._admit(op, address)

        return await self.core.submit(conversation, prompt, admission=guard, before_prompt=guard)

    async def follow_up(self, op, job_id, prompt):
        job = self._owned(op, job_id)

        def guard():
            self._admit(op, job.conversation.agent)
            if job.status != JobStatus.COMPLETED or not self._current(job):
                raise SelectionChanged("a newer or unfinished turn exists")

        guard()
        return await self.core.submit(
            job.conversation,
            prompt,
            acp_session_id=job.acp_session_id,
            create_session=False,
            admission=guard,
        )

    async def cancel(self, op, job_id):
        job = self._owned(op, job_id)
        if job.status != JobStatus.RUNNING:
            raise SelectionChanged("turn already finished")
        return await self.core.cancel_job(job_id)

    async def decide(self, op, job_id, approval_id, decision):
        if "approve" not in op.device.permissions:
            raise PolicyDenied("approval grant required")
        job = self._owned(op, job_id)
        for item in self._pending(op, job):
            if item.id != approval_id:
                continue
            if decision not in _decision(item)["choices"]:
                raise PolicyDenied("option unavailable")
            option = item.request.option(decision)
            self.core.resolve_approval(
                approval_id, option.option_id, channel="web", actor="web:" + op.device.id
            )
            return job
        raise ApprovalNotFound("decision expired")
