"""Project already authorized observations. No lookup, cross-source join or retry."""

from __future__ import annotations

import re
from datetime import datetime
from typing import get_args

from acp_gateway.connectors.addresses import COMPUTER_ID
from acp_gateway.connectors.mesh_config import MAX_RELAYS, MAX_ROUTES, SAMPLE_LIFETIME
from acp_gateway.connectors.mesh_health import REPORT_PERIOD
from acp_gateway.connectors.mesh_selection import OrderReason
from acp_gateway.connectors.protocol import ProbeResult
from acp_gateway.log import redact_text

_JOB = r"[A-Za-z0-9_-]{1,64}"
_UNKNOWN = "unknown"
_CATEGORIES = {
    "auth-required": "responded",  # WSS challenge, not a login or an agent check
    "relay-denied": "refused",
    "certificate": "trust",
    "tls": "trust",
    "unexpected-accept": "trust",
    "wrong-path": "protocol",
    "wrong-response": "protocol",
    "probe-unsupported": "protocol",
}
_PUBLICATION = (
    "not_published",
    "queued",
    "unconfirmed",
    "stopped",
    "stopped_unconfirmed",
    "expired",
    "expired_unconfirmed",
    "delivered",
    "conflict",
)


def _identifier(value, pattern):
    if (
        not isinstance(value, str)
        or not re.fullmatch(pattern, value)
        or re.fullmatch(r"acpc_[A-Za-z0-9_-]{43}", value)
        or redact_text(value) != value
    ):
        raise ValueError("invalid observation ID")
    return value


def _word(value, allowed):
    return value if isinstance(value, str) and value in allowed else _UNKNOWN


def _age(stamp, now, *, epoch=False):
    """Negative, missing, naive and unusable timestamps are never fresh."""
    if epoch:
        if type(stamp) is not int or stamp <= 0:
            return None
        seconds = int(now.timestamp()) - stamp
    else:
        if not isinstance(stamp, str) or len(stamp) > 40:
            return None
        try:
            seconds = (now - datetime.fromisoformat(stamp)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return int(seconds) if seconds >= 0 else None


def _empty(source, *, computer=None, task_id=None):
    return {
        "source": source,
        "computer": computer,
        "task_id": task_id,
        "device": {"status": _UNKNOWN, "contact": _UNKNOWN, "age_s": None},
        "path": {"kind": _UNKNOWN, "order_reason": _UNKNOWN, "probes": []},
        "endpoint": _UNKNOWN,
        "model_access": _UNKNOWN,
        "model_availability": _UNKNOWN,
        "execution": _UNKNOWN,
        "execution_age_s": None,
        "channel": _UNKNOWN,
        "delivery": _UNKNOWN,
        "receipt_age_s": None,
    }


def _kind(via):
    if not isinstance(via, list) or len(via) > MAX_RELAYS:
        return _UNKNOWN
    if not all(x is None or (isinstance(x, str) and re.fullmatch(COMPUTER_ID, x)) for x in via):
        return _UNKNOWN
    return "relay" if via else "direct"


def _probe(item, now, report_age, stale, path):
    age = _age(item.get("checked_at"), now)
    result = _word(item.get("result"), get_args(ProbeResult))
    duration = item.get("elapsed_ms")
    return {
        "kind": _kind(item.get("via")),
        "result": result,
        "matches_path": item["via"] == path if path is not None else None,
        "category": _CATEGORIES.get(result, "transport" if result != _UNKNOWN else _UNKNOWN),
        "age_s": age,
        "stale": stale
        or item.get("stale") is not False
        or age is None
        or report_age is None
        or not report_age <= age < SAMPLE_LIFETIME,
        "elapsed_ms": duration if type(duration) is int and 1 <= duration <= 60000 else None,
    }


def node(row, now):
    """No alias, neighbor, hop name, address or inference from a disconnect."""
    obs = _empty("node", computer=_identifier(row.get("id"), COMPUTER_ID))
    status = _word(row.get("status"), ("online", "offline", "disabled"))
    device = obs["device"]
    device["status"] = status
    link = row.get("link")
    if status not in ("online", "offline") or not isinstance(link, dict):
        return obs
    path = obs["path"]
    via = link.get("via")
    path["kind"] = _kind(via)
    if path["kind"] == "relay" and None not in via:
        path["order_reason"] = _word(link.get("order_reason"), get_args(OrderReason))
    # For offline computers 'since' is the end of a session, possibly a previous grant.
    start = _age(link.get("since"), now) if status == "online" else None
    if start is not None:
        device.update(contact="registration", age_s=start)
    health = link.get("health")
    if not isinstance(health, dict):
        return obs
    age = _age(health.get("reported_at"), now)
    latest = age is not None and (start is None or age <= start)
    if latest:
        device.update(contact="health", age_s=age)
    stale = (
        status != "online"
        or not latest
        or health.get("stale") is not False
        or age >= 3 * REPORT_PERIOD
    )
    checks = health.get("probes")
    if isinstance(checks, list):
        current = via if path["kind"] != _UNKNOWN and None not in via else None
        path["probes"] = [
            _probe(p, now, age, stale, current)
            for p in checks[: MAX_ROUTES + 1]
            if isinstance(p, dict) and _kind(p.get("via")) != _UNKNOWN and None not in p["via"]
        ]
    return obs


def task(row, now):
    """A channel can fail even after the dispatcher has saved a completed turn."""
    obs = _empty("task", task_id=_identifier(row.get("id"), _JOB))
    obs.update(
        needs_approval=row.get("needs_approval")
        if type(row.get("needs_approval")) is bool
        else None,
        receipt_uncertain=row.get("delivery") == "unknown",
        channel=_word(row.get("channel"), ("cli", "telegram", "mcp", "web")),
        execution=_word(
            row.get("status"), ("running", "completed", "failed", "cancelled", "interrupted")
        ),
        execution_age_s=_age(row.get("finished_at"), now),
        delivery=_word(
            row.get("delivery"), ("waiting", "pending", "sending", "delivered", "failed")
        ),
    )
    return obs


def offline(row, now, *, receipt=False):
    """Read only one retained record. A stored copy does not prove receipt of its ACK."""
    obs = _empty(
        "receipt" if receipt else "connector",
        computer=_identifier(row.get("computer"), COMPUTER_ID),
        task_id=_identifier(row.get("task_id"), "[a-f0-9]{32}"),
    )
    action = _word(row.get("action"), ("agent-check", "test-report"))
    obs.update(action=action, channel="dispatcher")
    if action == _UNKNOWN:
        return obs
    obs.update(
        execution=_word(
            row.get("state"), ("prepared", "queued", "succeeded", "failed", "cancelled", "expired")
        ),
        execution_age_s=_age(row.get("updated_at"), now, epoch=True),
    )
    if receipt:
        obs.update(delivery="stored", receipt_age_s=_age(row.get("received_at"), now, epoch=True))
        # The sender clock can be ahead even after both timestamps are in the past.
        if (
            obs["execution_age_s"] is not None
            and obs["receipt_age_s"] is not None
            and obs["execution_age_s"] < obs["receipt_age_s"]
        ):
            obs["execution_age_s"] = None
    else:
        obs["delivery"] = _word(row.get("delivery"), _PUBLICATION)
    if action == "agent-check":
        outcome = row.get("result") or {}
        obs.update(
            model_access="disabled",
            model_availability="unverified",
            endpoint=_word(
                outcome.get("endpoint"),
                ("reachable", "unavailable", "auth-required", "incompatible"),
            ),
        )
    return obs


def page(observations, next_before=None):
    cursor = _identifier(next_before, _JOB) if next_before is not None else None
    if cursor and (not observations or observations[-1]["task_id"] != cursor):
        raise ValueError("invalid task cursor")
    return {"version": 1, "observations": observations, "next_before": cursor}
