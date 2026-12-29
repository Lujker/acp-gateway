"""In-memory permission RPCs, human decisions, deadlines and durable audit."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from acp_gateway.agents.client import PermissionRequest
from acp_gateway.channels.base import Channel
from acp_gateway.core.bus import ApprovalRequested, ApprovalResolved, ApprovalTransferred, EventBus
from acp_gateway.core.errors import ApprovalNotFound, PolicyDenied
from acp_gateway.core.policy import Policy
from acp_gateway.log import get_logger
from acp_gateway.storage import ApprovalAudit, Conversation, Store
from acp_gateway.storage.records import utcnow


@dataclass(frozen=True)
class Approval:
    id: str
    job_id: str
    conversation: Conversation
    request: PermissionRequest
    requested_at: datetime
    expires_at: datetime
    approver_channels: tuple[str, ...]


@dataclass(frozen=True)
class ApprovalResult:
    option_id: str | None
    outcome: str
    reason: str | None = None


@dataclass(frozen=True)
class DecisionTransfer:
    source: str
    target: str
    expires_at: datetime
    live: Callable[[], bool] = field(repr=False)


@dataclass
class _Pending:
    approval: Approval
    future: asyncio.Future[ApprovalResult]
    deadline: float
    sessions: dict[str, frozenset[str] | None] = field(repr=False)
    transfer: DecisionTransfer | None = None


class ApprovalManager:
    def __init__(
        self,
        store: Store,
        bus: EventBus,
        policy: Policy,
        channels: Callable[[], Mapping[str, Channel]],
    ) -> None:
        self._store, self._bus, self._policy, self._channels = store, bus, policy, channels
        self._pending: dict[str, _Pending] = {}
        self._closed = False
        self._log = get_logger(__name__)

    def _eligible(self, name: str) -> bool:
        channel = self._channels().get(name)
        return channel is not None and self._policy.can_approve(channel)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def waiting_jobs(self, visible: Callable[[Conversation], bool]) -> frozenset[str]:
        """Only report which visible jobs are waiting. Never create an approver lease."""
        return frozenset(
            pending.approval.job_id
            for pending in self._pending.values()
            if pending.approval.approver_channels and visible(pending.approval.conversation)
        )

    def _available(self, pending: _Pending, name: str, actor: str | None = None) -> bool:
        if (
            name not in pending.approval.approver_channels
            or not self._eligible(name)
            or asyncio.get_running_loop().time() >= pending.deadline
            or not self._channels()[name].can_review(pending.approval)
        ):
            return False
        if transfer := pending.transfer:
            return (
                name == "web"
                and (actor is None or actor == "web:" + transfer.target)
                and transfer.live()
            )
        return self._channels()[name].can_answer(
            pending.approval.conversation, pending.sessions[name], actor
        )

    def accessible(self, approval_id: str, channel: str, actor: str) -> bool:
        item = self._pending.get(approval_id)
        return item is not None and self._available(item, channel, actor)

    def windows(
        self, visible: Callable[[Conversation], bool], *, channels: frozenset[str]
    ) -> dict[str, list[dict]]:
        """Only times and live channels. Device IDs, arguments and leases stay private."""
        windows: dict[str, list[dict]] = {}
        for item in self._pending.values():
            approval = item.approval
            if not approval.approver_channels or not visible(approval.conversation):
                continue
            names = [
                name
                for name in approval.approver_channels
                if name in channels
                and self._available(item, name)
                and any(self._policy.option_allowed(o.kind, name) for o in approval.request.options)
            ]
            windows.setdefault(approval.job_id, []).append(
                {
                    "channels": names,
                    "expires_at": item.transfer.expires_at
                    if item.transfer
                    else approval.expires_at,
                }
            )
        return windows

    def pending(self, channel: str, *, actor: str | None = None) -> list[Approval]:
        if not self._eligible(channel):
            raise PolicyDenied("this channel is not a connected human approver")
        result = []
        for item in self._pending.values():
            if self._available(item, channel, actor):
                view = self._view(item.approval, channel)
                if item.transfer:
                    view = replace(view, expires_at=item.transfer.expires_at)
                result.append(view)
        return result

    def transfer(self, job_id: str, approval_id: str, grant: DecisionTransfer) -> None:
        """No yield between validating both presences, recording and changing the audience."""
        pending = self._pending.get(approval_id)
        if not pending or pending.approval.job_id != job_id or pending.transfer:
            raise ApprovalNotFound("decision not available")
        conv = pending.approval.conversation
        if (
            conv.channel != "web"
            or not conv.key.startswith(grant.source + ".")
            or grant.target == grant.source
            or not self._available(pending, "web", "web:" + grant.source)
            or not grant.live()
        ):
            raise PolicyDenied("handoff unavailable")
        self._store.activity.handoff(job_id, approval_id, grant.target)
        pending.transfer = replace(
            grant, expires_at=min(grant.expires_at, pending.approval.expires_at)
        )
        self._bus.publish(ApprovalTransferred(conv, approval_id))

    def transfers(self, job_id: str, source: str) -> list[dict]:
        return [
            {
                "id": item.approval.id,
                "target_id": item.transfer.target,
                "active": self._available(item, "web"),
                "expires_at": item.transfer.expires_at,
            }
            for item in self._pending.values()
            if item.approval.job_id == job_id and item.transfer and item.transfer.source == source
        ]

    def withdraw(self, job_id: str, approval_id: str, source: str) -> None:
        pending = self._pending.get(approval_id)
        if not (
            pending
            and pending.approval.job_id == job_id
            and pending.transfer
            and pending.transfer.source == source
        ):
            raise ApprovalNotFound("decision not available")
        self._finish(
            pending, None, "cancelled", "handoff withdrawn", channel="web", actor="web:" + source
        )

    def _view(self, approval: Approval, channel: str) -> Approval:
        options = tuple(
            o for o in approval.request.options if self._policy.option_allowed(o.kind, channel)
        )
        return replace(
            approval,
            request=replace(
                approval.request, options=options, raw_input=deepcopy(approval.request.raw_input)
            ),
        )

    async def request(
        self,
        conversation: Conversation,
        job_id: str,
        request: PermissionRequest,
        *,
        automatic: dict | None = None,
    ) -> ApprovalResult:
        now = utcnow()
        timeout = self._policy.settings.approval_timeout_seconds
        sessions = (
            {}
            if automatic is not None
            else {
                name: channel.approval_sessions(conversation)
                for name, channel in self._channels().items()
                if self._eligible(name) and channel.accepts_approval(conversation)
            }
        )
        channels = tuple(
            name for name, audience in sessions.items() if audience is None or audience
        )
        approval = Approval(
            secrets.token_hex(12),
            job_id,
            conversation,
            deepcopy(request),
            now,
            now + timedelta(seconds=timeout),
            channels,
        )
        channels = tuple(name for name in channels if self._channels()[name].can_review(approval))
        approval = replace(approval, approver_channels=channels)
        loop = asyncio.get_running_loop()
        self._store.activity.requested(job_id, approval.id)
        pending = _Pending(approval, loop.create_future(), loop.time() + timeout, sessions)
        self._pending[approval.id] = pending
        if self._closed:
            return self._finish(pending, None, "cancelled", "the gateway is stopping")
        if not self._policy.settings.allow_approvals:
            return self._reject(pending, "policy_denied", "approvals are disabled by policy")
        if automatic is not None:
            channel, actor = automatic.get("channel"), automatic.get("actor")
            if (
                automatic.get("mode") != "auto"
                or channel != "telegram"
                or conversation.channel != channel
                or actor != f"telegram:{conversation.key}"
                or channel not in self._policy.settings.approver_channels
            ):
                return self._reject(pending, "policy_denied", "invalid automatic authorization")
            option = request.option("allow_once")
            if option is None:
                return self._reject(pending, "policy_denied", "no allow-once option available")
            # Audit must commit before the allow reaches the agent; no persistent
            # upstream trust or allow-always decision is granted.
            return self._finish(
                pending,
                option.option_id,
                "approved",
                "explicit dialogue execution mode: auto",
                channel=channel,
                actor=actor,
            )
        if not channels:
            return self._reject(pending, "unavailable", "no human approver is connected")
        if not any(self._view(approval, name).request.options for name in channels):
            return self._reject(pending, "policy_denied", "the agent offers no permitted options")
        for name in channels:
            self._bus.publish(ApprovalRequested(conversation, self._view(approval, name), name))
        try:
            return await asyncio.wait_for(asyncio.shield(pending.future), timeout)
        except TimeoutError:
            return self._reject(pending, "timed_out", "approval timed out")
        except asyncio.CancelledError:
            if approval.id in self._pending:
                self._finish(pending, None, "cancelled", "the turn was cancelled")
            raise

    def resolve(self, approval_id: str, option_id: str, *, channel: str, actor: str) -> None:
        if not actor.strip() or not self._eligible(channel):
            raise PolicyDenied("an authenticated human in a connected approver channel is required")
        pending = self._pending.get(approval_id)
        if pending is None:
            raise ApprovalNotFound("approval not found or already settled")
        if channel not in pending.approval.approver_channels:
            raise PolicyDenied("this approval was not routed to this channel")
        if asyncio.get_running_loop().time() >= pending.deadline:
            self._reject(pending, "timed_out", "approval timed out")
            raise ApprovalNotFound("approval expired")
        if not self._available(pending, channel, actor):
            raise PolicyDenied("this session cannot answer this request")
        option = next(
            (o for o in pending.approval.request.options if o.option_id == option_id), None
        )
        if (
            option is None
            or not self._policy.option_allowed(option.kind, channel)
            or not self._channels()[channel].can_review(pending.approval, option.kind)
        ):
            raise PolicyDenied("this approval option is not permitted")
        self._finish(
            pending,
            option_id,
            "approved" if option.kind.startswith("allow") else "rejected",
            channel=channel,
            actor=actor,
        )

    def _reject(self, pending: _Pending, outcome: str, reason: str) -> ApprovalResult:
        option = pending.approval.request.option("reject_once")
        return self._finish(pending, option.option_id if option else None, outcome, reason)

    def _finish(
        self,
        pending: _Pending,
        option_id: str | None,
        outcome: str,
        reason: str | None = None,
        *,
        channel: str | None = None,
        actor: str | None = None,
    ) -> ApprovalResult:
        approval, req = pending.approval, pending.approval.request
        if approval.id not in self._pending:
            # A deadline callback and a human decision can become ready together.
            # The first settled decision wins and is audited exactly once.
            if pending.future.done() and not pending.future.cancelled():
                return pending.future.result()
            raise ApprovalNotFound("approval not found or already settled")
        result = ApprovalResult(option_id, outcome, reason)
        try:
            # If audit persistence fails, no allow response may reach the agent.
            self._store.record_approval(
                ApprovalAudit(
                    id=approval.id,
                    job_id=approval.job_id,
                    conversation=approval.conversation,
                    acp_session_id=req.session_id,
                    tool_call_id=req.tool_call_id,
                    title=req.title,
                    kind=req.kind,
                    raw_input=req.raw_input,
                    requested_at=approval.requested_at,
                    resolved_at=utcnow(),
                    outcome=outcome,
                    option_id=option_id,
                    decided_channel=channel,
                    actor=actor,
                    reason=reason,
                )
            )
        except Exception:
            pending.future.cancel()
            raise
        finally:
            self._pending.pop(approval.id, None)
        if not pending.future.done():
            pending.future.set_result(result)
        self._bus.publish(
            ApprovalResolved(
                approval.conversation,
                approval.id,
                approval.job_id,
                outcome,
                option_id,
                channel,
                actor,
                reason,
                approval.approver_channels,
            )
        )
        return result

    def cancel_job(self, job_id: str) -> None:
        for pending in list(self._pending.values()):
            if pending.approval.job_id == job_id:
                try:
                    self._finish(pending, None, "cancelled", "the turn was cancelled")
                except Exception:
                    self._log.exception("could not audit cancelled approval")

    def close(self) -> None:
        self._closed = True
        for pending in list(self._pending.values()):
            try:
                self._finish(pending, None, "cancelled", "the gateway stopped")
            except Exception:
                self._log.exception("could not audit approval on shutdown")
