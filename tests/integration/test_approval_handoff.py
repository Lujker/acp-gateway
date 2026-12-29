"""Identity, continuity and single use across independently paired browsers."""

import asyncio

import pytest
from test_web_actions import API, PAIR, TASKS, authorize, launch, op, wait_approval
from test_web_actions import control as control

from acp_gateway.core.errors import PolicyDenied

RIGHTS = ["control", "results", "approve", "handoff"]


async def pair(c, prompt="ask", *, source=RIGHTS, target=RIGHTS):
    first = await authorize(c, permissions=source)
    second = await authorize(c, c.other, permissions=target)
    job = (await launch(c, prompt)).json()["job_id"]
    approval = await wait_approval(c, job)
    route = f"{TASKS}/{job}"
    assert (await c.other.get(route)).status_code == 404
    return first, second, job, route, approval["id"]


async def offer(c, route, approval_id, second):
    (recipient,) = (await c.phone.get(route)).json()["handoff_targets"]
    assert recipient["id"] == second and recipient["name"] == "phone"
    return op(2, approval_id=approval_id, target_id=second, presence=recipient["presence"])


def decide(approval_id, n=5, decision="allow_once"):
    return op(n, approval_id=approval_id, decision=decision)


async def test_handoff_requires_two_owner_grants_and_a_live_selection(control):
    c = control
    for rights in (["handoff"], ["control", "results", "handoff"]):
        grant = {"name": "phone", "computer": "home", "channels": ["web"], "permissions": rights}
        assert (await c.owner.post(PAIR, json=grant)).status_code == 422
        assert (await c.owner.post("/client-sessions", json=grant)).status_code == 422
    _, second, job, route, approval = await pair(c, target=RIGHTS[:-1])
    assert not (await c.phone.get(route)).json().get("handoff_targets")
    unavailable = op(2, approval_id=approval, target_id=second, presence="b" * 24)
    assert (await c.phone.post(route + "/handoff", json=unavailable)).status_code == 403
    assert (await c.other.post(route + "/decide", json=decide(approval))).status_code == 404
    assert (await c.phone.post(route + "/decide", json=decide(approval))).status_code == 200
    assert (await c.core.wait(job, 1)).answer == "yes"


async def test_only_the_transferred_decision_reaches_the_other_browser(control):
    c = control
    c.core.policy.settings.approver_channels.append("cli")
    lease = c.app.state.cli.attach("owner")
    first, second, job, route, approval = await pair(c)
    link = "/api/v1/tasks/" + job
    before = await c.other.get(link)
    (window,) = before.json()["approval_windows"]
    assert set(window["channels"]) == {"web", "cli"} and window["expires_at"]
    assert all(value not in before.text for value in (approval, first, second, "file.txt"))
    payload = await offer(c, route, approval, second)
    cross = payload | op(7, target_id=first)
    assert (await c.phone.post(route + "/handoff", json=cross)).status_code == 403
    for _ in range(2):
        assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    assert (await c.phone.post(route + "/handoff", json=payload | op(3))).status_code == 409
    assert c.core.pending_approvals("cli") == []
    with pytest.raises(PolicyDenied):
        c.core.resolve_approval(approval, "yes", channel="cli", actor="owner")
    c.app.state.cli.detach(lease)
    current = (await c.phone.get(route)).json()
    assert current["can_cancel"] and not current["approvals"]
    assert current["handoffs"][0]["id"] == approval
    assert (await c.phone.post(route + "/decide", json=decide(approval))).status_code == 409
    delegated = (await c.other.get(route)).json()
    assert not delegated["can_cancel"] and not delegated["can_continue"]
    assert not delegated.get("handoff_targets")
    assert delegated["approvals"][0]["id"] == approval
    assert delegated["approvals"][0]["delegated"]
    assert (await c.other.post(route + "/cancel", json=op(8))).status_code == 404
    assert (await c.other.post(route + "/handoff", json=payload)).status_code == 404
    assert (await c.other.post(route + "/decide", json=decide(approval))).status_code == 200
    assert (await c.core.wait(job, 1)).answer == "yes"
    assert (await c.other.get(route)).status_code == 404
    assert (await c.other.post(route + "/continue", json=op(6, prompt="x"))).status_code == 404
    (audit,) = c.core.store.approval_audit(job)
    assert audit.actor == "web:" + second and audit.outcome == "approved"
    timeline = await c.other.get(link + "/timeline")
    kinds = [event["kind"] for event in timeline.json()["events"]]
    assert kinds[1:4] == ["approval_requested", "approval_handoff", "approval_approved"]
    assert all(value not in timeline.text for value in (approval, first, second, "file.txt"))
    conn = c.core.store._conn
    assert audit.handoff_to == second and audit.handed_at is not None
    conn.execute("DELETE FROM approvals_audit WHERE id=?", (approval,))
    assert conn.execute("SELECT COUNT(*) FROM approval_handoffs").fetchone()[0] == 0
    assert not conn.execute(
        "SELECT 1 FROM job_activity WHERE approval_id=?", (approval,)
    ).fetchall()


@pytest.mark.parametrize("reason", ["source", "recipient", "policy", "absent", "restart"])
async def test_no_implicit_return_or_revival_after_loss_of_authority(control, reason):
    c = control
    devices = c.app.state.client_devices
    now = devices.clock()
    devices.clock = lambda: now
    first, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    if reason in {"source", "recipient"}:
        revoked = first if reason == "source" else second
        assert (await c.owner.delete("/client-sessions/" + revoked)).status_code == 204
    elif reason == "policy":
        c.core.policy.settings.allow_approvals = False
    elif reason == "restart":
        await c.core.channels["web"].stop()
        await c.core.channels["web"].start(c.core)
    else:
        now += 45
    for phone in (c.phone, c.other):
        await phone.get(API + "/agents")
    for phone in (c.other, c.phone):
        reply = await phone.post(route + "/decide", json=decide(approval))
        assert reply.status_code in {401, 403, 404, 409}
    assert not c.core.store.approval_audit(job)
    c.core.approvals.cancel_job(job)
    assert (await c.core.wait(job, 1)).answer != "yes"
    assert len(c.agent.sent) == 1


async def test_an_expired_web_presence_cannot_reclaim_its_original_decision(control):
    c = control
    await authorize(c)
    job = (await launch(c, "ask")).json()["job_id"]
    approval = (await wait_approval(c, job))["id"]
    devices = c.app.state.client_devices
    now = devices.clock() + 46
    devices.clock = lambda: now
    route = f"{TASKS}/{job}"
    assert (await c.phone.get(route)).json()["approvals"] == []
    (window,) = (await c.phone.get("/api/v1/tasks/" + job)).json()["approval_windows"]
    assert window["channels"] == []
    assert (await c.phone.post(route + "/decide", json=decide(approval))).status_code == 409
    await c.core.cancel_job(job)


async def test_handoff_is_bound_to_the_selected_target_presence(control):
    c = control
    devices = c.app.state.client_devices
    now = devices.clock()
    devices.clock = lambda: now
    _, second, job, route, approval = await pair(c)
    stale = await offer(c, route, approval, second)
    now += 25
    await c.phone.get(route)
    now += 21
    await c.other.get(API + "/agents")
    assert (await c.phone.post(route + "/handoff", json=stale)).status_code == 403
    assert (await c.other.get(route)).status_code == 404
    await c.core.cancel_job(job)


async def test_no_elevation_of_masked_input_and_explicit_withdrawal(control):
    c = control
    _, second, job, route, approval = await pair(c, "sensitive")
    payload = await offer(c, route, approval, second)
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    transferred = await c.other.get(route)
    assert "secret-fixture" not in transferred.text
    assert transferred.json()["approvals"][0]["choices"] == ["reject_once"]
    assert (await c.other.post(route + "/decide", json=decide(approval))).status_code == 403
    withdraw = op(7, approval_id=approval)
    assert (await c.other.post(route + "/withdraw", json=withdraw)).status_code == 404
    assert (await c.phone.post(route + "/withdraw", json=withdraw)).status_code == 200
    assert (await c.core.wait(job, 1)).answer != "yes"
    (audit,) = c.core.store.approval_audit(job)
    assert audit.outcome == "cancelled" and audit.actor == "web:" + c.phone.headers["X-ACP-Device"]


@pytest.mark.parametrize("transfer_first", [True, False])
async def test_only_one_winner_when_the_first_device_also_answers(control, transfer_first):
    c = control
    _, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    handoff = c.phone.post(route + "/handoff", json=payload)
    initial = c.phone.post(route + "/decide", json=decide(approval))
    results = await asyncio.gather(*([handoff, initial] if transfer_first else [initial, handoff]))
    assert sorted(r.status_code for r in results) == [200, 409]
    if (await c.other.get(route)).status_code == 200:
        replies = await asyncio.gather(
            c.other.post(route + "/decide", json=decide(approval)),
            c.phone.post(route + "/withdraw", json=op(8, approval_id=approval)),
        )
        assert sorted(r.status_code for r in replies) in ([200, 409], [200, 404])
    await c.core.wait(job, 1)
    assert len(c.core.store.approval_audit(job)) == len(c.agent.sent) == 1


async def test_no_transfer_without_durable_record(control):
    c = control
    _, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    conn = c.core.store._conn
    conn.execute("PRAGMA query_only=ON")
    try:
        assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 409
        assert (await c.other.get(route)).status_code == 404
        assert (await c.phone.get(route)).json()["approvals"][0]["id"] == approval
    finally:
        conn.execute("PRAGMA query_only=OFF")
    await c.core.cancel_job(job)


async def test_task_link_and_explicit_target_do_not_bridge_computers(control):
    c = control
    await authorize(c, permissions=RIGHTS)
    other = await authorize(c, c.other, permissions=RIGHTS, computer="office")
    await c.other.get(API + "/agents")
    job = (await launch(c, "ask")).json()["job_id"]
    approval = (await wait_approval(c, job))["id"]
    route = f"{TASKS}/{job}"
    assert (await c.other.get("/api/v1/tasks/" + job)).status_code == 404
    assert (await c.phone.get(route)).json()["handoff_targets"] == []
    presence = c.core.channels["web"]._operators[other].presence
    body = op(2, approval_id=approval, target_id=other, presence=presence)
    assert (await c.phone.post(route + "/handoff", json=body)).status_code == 403
    assert (await c.other.get(route)).status_code == 404
    await c.core.cancel_job(job)


async def test_handoff_does_not_replace_the_original_deadline(control):
    c = control
    _, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    pending = c.core.approvals._pending[approval]
    original = pending.deadline
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    assert pending.deadline == original
    pending.deadline = asyncio.get_running_loop().time()
    assert (await c.other.post(route + "/decide", json=decide(approval))).status_code == 404
    assert not c.core.store.approval_audit(job)
    await c.core.cancel_job(job)


async def test_handoff_is_never_an_authorization_for_the_next_turn(control):
    c = control
    _, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    assert (await c.other.post(route + "/decide", json=decide(approval))).status_code == 200
    assert (await c.core.wait(job, 1)).answer == "yes"
    next_job = (await c.phone.post(route + "/continue", json=op(11, prompt="ask"))).json()["job_id"]
    again = await wait_approval(c, next_job)
    assert again["id"] != approval and next_job != job
    assert (await c.other.get(f"{TASKS}/{next_job}")).status_code == 404
    assert (
        await c.other.post(f"{TASKS}/{next_job}/decide", json=decide(again["id"], 12))
    ).status_code == 404
    await c.core.cancel_job(next_job)


async def test_review_handoff_persists_past_bounded_history_and_job_expiry(control):
    from datetime import UTC, datetime, timedelta

    c = control
    c.agent.finish.clear()
    _, second, job, route, approval = await pair(c)
    payload = await offer(c, route, approval, second)
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 200
    assert (
        await c.phone.post(route + "/withdraw", json=op(7, approval_id=approval))
    ).status_code == 200
    store = c.core.store
    # The agent can continue to generate events after a declined action.
    for _ in range(65):
        store.activity.link(job, "relay_parked")
    c.agent.finish.set()
    await c.core.wait(job, 1)
    assert store._conn.execute("SELECT COUNT(*) FROM job_activity").fetchone()[0] == 64
    (decision,) = store.approval_audit(job)
    assert decision.handoff_to == second and decision.handed_at
    later = datetime.now(UTC) + timedelta(days=1)
    assert store.prune_jobs(later) == 1
    assert store.approval_audit()[0].handoff_to == second
    assert store.prune_approval_audit(later) == 1
    assert store._conn.execute("SELECT COUNT(*) FROM approval_handoffs").fetchone()[0] == 0


async def test_review_handoff_cannot_take_a_masked_allow_only_request_away_from_cli(control):
    c = control
    c.core.policy.settings.approver_channels.append("cli")
    lease = c.app.state.cli.attach("owner")
    await authorize(c, permissions=RIGHTS)
    second = await authorize(c, c.other, permissions=RIGHTS)
    await c.other.get(API + "/agents")
    job = (await launch(c, "masked-allow-only")).json()["job_id"]
    async with asyncio.timeout(2):
        while not c.core.pending_approvals("cli"):
            await asyncio.sleep(0.01)
    (item,) = c.core.pending_approvals("cli")
    route = f"{TASKS}/{job}"
    view = (await c.phone.get(route)).json()
    assert not view.get("handoff_targets")
    assert (await c.phone.get("/api/v1/tasks/" + job)).json()["approval_windows"][0][
        "channels"
    ] == ["cli"]
    presence = c.core.channels["web"]._operators[second].presence
    payload = op(3, approval_id=item.id, target_id=second, presence=presence)
    assert (await c.phone.post(route + "/handoff", json=payload)).status_code == 403
    assert c.core.pending_approvals("cli") == [item]
    c.app.state.cli.detach(lease)
    await c.core.cancel_job(job)
