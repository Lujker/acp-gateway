"""Connections to ACP agents."""

from typing import TYPE_CHECKING

from acp_gateway.agents.errors import (
    AgentError,
    AgentUnavailable,
    AuthenticationFailed,
    ModeNotAvailable,
    PromptFailed,
    SessionBusy,
    SessionFenced,
    SessionInterrupted,
    SessionNotFound,
    TLSFingerprintMismatch,
    TransportDisconnected,
    TurnFailed,
)

if TYPE_CHECKING:
    from acp_gateway.agents.client import (
        AgentClient,
        AgentReply,
        PermissionHandler,
        PermissionOption,
        PermissionRequest,
        reject_all,
    )

__all__ = [
    "AgentClient",
    "AgentError",
    "AgentReply",
    "AgentUnavailable",
    "AuthenticationFailed",
    "ModeNotAvailable",
    "PermissionHandler",
    "PermissionOption",
    "PermissionRequest",
    "PromptFailed",
    "SessionBusy",
    "SessionFenced",
    "SessionInterrupted",
    "SessionNotFound",
    "TLSFingerprintMismatch",
    "TransportDisconnected",
    "TurnFailed",
    "reject_all",
]


def __getattr__(name: str):
    # Local mesh and configuration commands use agent errors and transport
    # helpers, but do not need the ACP client or its full schema.
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from acp_gateway.agents import client

    value = getattr(client, name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()).union(__all__))
