"""One device owns the turn. It can explicitly delegate one live decision."""

from __future__ import annotations

import json
import secrets
import unicodedata
from dataclasses import dataclass, field

from acp_gateway.channels.base import Channel
from acp_gateway.core.approvals import DecisionTransfer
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

_PRESENCE_SECONDS = 45


@dataclass
class Operator:
    device: Device
    last_seen: float
    operations: dict = field(default_factory=dict, repr=False)
    presence: str = field(default_factory=lambda: secrets.token_hex(12), repr=False)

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
        if now - op.last_seen >= _PRESENCE_SECONDS:
            # Keep idempotency receipts, but never resurrect old decisions.
            op.presence = secrets.token_hex(12)
        op.last_seen = now
        return op

    def _present(self, op: Operator) -> bool:
        return (
            self._operators.get(op.device.id) is op
            and "approve" in op.device.permissions
            and self.devices.clock() - op.last_seen < _PRESENCE_SECONDS
            and self.devices.live(op.device)
        )

    def _active(self):
        for op in self._operators.values():
            if self._present(op):
                yield op

    @property
    def connected(self) -> bool:
        return any(self._active())

    def accepts_approval(self, conversation) -> bool:
        return any(op.owns(conversation) for op in self._active())

    def approval_sessions(self, conversation):
        return frozenset(op.presence for op in self._active() if op.owns(conversation))

    def can_review(self, approval, kind=None):
        choices = _decision(approval)["choices"]
        return bool(choices) if kind is None else kind in choices

    def can_answer(self, conversation, sessions, actor):
        return any(
            op.presence in sessions
            and op.owns(conversation)
            and (actor is None or actor == "web:" + op.device.id)
            for op in self._active()
        )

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

    def _review(self, op, job_id):
        job = self.core.job(job_id)
        owner = op.owns(job.conversation)
        pending = []
        if (
            op.device.scope.allows(job.conversation)
            and self._present(op)
            and self.core.policy.can_approve(self)
        ):
            pending = [
                item
                for item in self.core.approvals.pending("web", actor="web:" + op.device.id)
                if item.job_id == job.id and item.conversation == job.conversation
            ]
        if not owner and not pending:
            raise JobNotFound("task not available to this grant")
        return job, owner, pending

    def _eligible_target(self, source, target, conversation):
        return (
            source is not target
            and source.owns(conversation)
            and target.device.scope.allows(conversation)
            and source.device.scope.computer == target.device.scope.computer
            and all(
                "handoff" in op.device.permissions and self._present(op) for op in (source, target)
            )
        )

    def inspect(self, op, job_id):
        job, owner, pending = self._review(op, job_id)
        running = job.status == JobStatus.RUNNING
        data = {
            "can_continue": owner
            and job.status == JobStatus.COMPLETED
            and self._current(job)
            and job.conversation.agent in self.agents(op),
            "can_cancel": owner and running and self.core.policy.settings.allow_cancel,
            "approvals": [
                _decision(item) | ({} if owner else {"delegated": True}) for item in pending
            ],
        }
        if owner and running and "handoff" in op.device.permissions:
            data["handoffs"] = self.core.approvals.transfers(job_id, op.device.id)
            if pending:
                data["handoff_targets"] = [
                    {"id": other.device.id, "name": other.device.name, "presence": other.presence}
                    for other in self._active()
                    if self._eligible_target(op, other, job.conversation)
                ]
        return data

    async def handoff(self, op, job_id, approval_id, target_id, presence):
        job = self._owned(op, job_id)
        target = self._operators.get(target_id)
        if target is None or "handoff" not in op.device.permissions:
            raise PolicyDenied("target unavailable")
        original = op.presence

        def live():
            return (
                original == op.presence
                and presence == target.presence
                and self._eligible_target(op, target, job.conversation)
            )

        self.core.approvals.transfer(
            job_id,
            approval_id,
            DecisionTransfer(
                op.device.id,
                target_id,
                min(op.device.expires_at, target.device.expires_at),
                live,
            ),
        )
        return job

    async def withdraw(self, op, job_id, approval_id):
        job = self._owned(op, job_id)
        self.core.approvals.withdraw(job_id, approval_id, op.device.id)
        return job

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
        job, _, pending = self._review(op, job_id)
        for item in pending:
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
