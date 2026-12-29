"""Interpret a saved agent check. No network, profile lookup or model inference."""

_STEPS = {
    ("prepared", None): ("pending", "check-permission"),
    ("cancelled", None): ("not-started", "prepare-new-id"),
    ("expired", None): ("not-started", "prepare-new-id"),
    ("unknown", None): ("reserved", "read-same-id"),
    ("succeeded", "reachable"): ("completed", "recorded-only"),
    ("failed", "auth-required"): ("completed", "check-credentials"),
    ("failed", "incompatible"): ("completed", "check-protocol"),
    ("failed", "unavailable"): ("completed", "check-local-agent"),
}


def explain_check(task):
    """Project only shared fields. A reserved ID may still be in flight."""
    result = task.get("result")
    endpoint = result["endpoint"] if result else None
    step = _STEPS.get((task["state"], endpoint))
    if task["action"] != "agent-check" or step is None:
        raise ValueError("expected a recorded agent check")
    admission, next_step = step
    return {
        "computer": task["computer"],
        "task_id": task["task_id"],
        "action": "agent-check",
        "state": task["state"],
        "updated_at": task["updated_at"],
        "admission": admission,
        "endpoint": endpoint,
        "model_access": "disabled",
        "model_availability": "unverified",
        "next_step": next_step,
    }
