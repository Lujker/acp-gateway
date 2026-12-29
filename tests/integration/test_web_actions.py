"""Real device grants, admission, authorization, jobs and audit with a memory-only agent."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from acp_gateway.agents.client import PermissionOption, PermissionRequest
from acp_gateway.agents.events import MessageChunk, TurnFinished
from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.config import AgentProfile, PolicySettings, WebSettings
from acp_gateway.core import GatewayCore
from acp_gateway.storage import Conversation, JobStatus, Store

SITE = "https://access.example.org"
HEADERS = {"Origin": SITE, "X-ACP-Client": "1"}
PAIR = "/client-sessions/pair"
API = "/control/v1"
TASKS = API + "/tasks"
ADDRESS = "desk.example.org/codex"


class EchoAgent:
    def __init__(self):
        self.profile = AgentProfile(
            alias="codex", backend="connector", computer_id="home", default_cwd="/fixture"
        )
        self.sent = []
        self.created = 0
        self.opening = asyncio.Event()
        self.start = asyncio.Event()
        self.start.set()
        self.stop = asyncio.Event()
        self.finish = asyncio.Event()
        self.finish.set()

    def set_permission_handler(self, handler):
        self.request = handler

    async def close(self):
        pass

    async def new_session(self, cwd):
        self.created += 1
        self.opening.set()
        await self.start.wait()
        return f"native-{self.created}"

    async def cancel(self, sid):
        self.stop.set()

    async def prompt(self, sid, text, **kwargs):
        self.sent.append((sid, text))
        if text == "wait":
            await self.stop.wait()
            yield TurnFinished(sid, "cancelled")
            return
        if text in {"ask", "sensitive", "large-id", "masked-allow-only"}:
            raw = {"path": "file.txt"} if text == "ask" else {"token": "secret-fixture"}
            if text == "large-id":
                raw = {"record": 9007199254740993}
            text = await self.request(
                PermissionRequest(
                    sid,
                    "tool",
                    "Inspect",
                    "read",
                    raw,
                    (
                        PermissionOption("yes", "OK", "allow_once"),
                        PermissionOption("always", "Always", "allow_always"),
                        PermissionOption("no", "Reject", "reject_once"),
                    )[: 1 if text == "masked-allow-only" else None],
                )
            )
        await self.finish.wait()
        yield MessageChunk(sid, text or "none")
        yield TurnFinished(sid, "end_turn")


@pytest.fixture
async def control():
    agent = EchoAgent()
    core = GatewayCore(
        Store.open(":memory:"),
        {"home/codex": agent},
        computer_aliases={"desk.example.org": "home"},
        policy=PolicySettings(approver_channels=["web"]),
    )
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(core, cli, SecretStr("local"), web=WebSettings(enabled=True, origin=SITE))
    computer = {
        "computer_id": "home",
        "enabled": True,
        "connected": True,
        "display_name": "Home",
        "advertised_agents": ["codex", "unknown"],
    }
    app.state.dispatcher = SimpleNamespace(status=lambda: [computer])
    await core.start()
    try:
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer local"},
            ) as owner,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app.state.web_app), base_url=SITE, headers=HEADERS
            ) as phone,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app.state.web_app), base_url=SITE, headers=HEADERS
            ) as other,
        ):
            yield SimpleNamespace(
                owner=owner,
                phone=phone,
                other=other,
                agent=agent,
                core=core,
                computer=computer,
                app=app,
            )
    finally:
        await core.close()


async def authorize(c, phone=None, permissions=None, *, computer="desk.example.org"):
    phone = phone or c.phone
    if permissions is None:
        permissions = ["control", "results", "approve"]
    grant = {
        "name": "phone",
        "computer": computer,
        "channels": ["web", "cli"],
        "permissions": permissions,
    }
    invitation = await c.owner.post(PAIR, json=grant)
    assert invitation.status_code == 201, invitation.text
    data = invitation.json()
    claim = await phone.post("/pair/claim", json={"ticket": data["url"].split("#pair=")[1]})
    result = await c.owner.post(
        PAIR + "/" + data["id"] + "/confirm", json={"code": claim.json()["code"]}
    )
    assert result.status_code == 200
    assert (await phone.post("/pair/finish", json={})).status_code == 200
    phone.headers["X-ACP-Device"] = result.json()["id"]
    return result.json()["id"]


def op(n, **kwargs):
    return {"request_id": f"{n:032x}", **kwargs}


async def launch(c, text="hello", n=1, phone=None, agent=ADDRESS):
    return await (phone or c.phone).post(TASKS, json=op(n, agent=agent, prompt=text))


async def wait_approval(c, job):
    async with asyncio.timeout(2):
        while job not in c.core.approvals.waiting_jobs(lambda _: True):
            await asyncio.sleep(0.01)
    response = await c.phone.get(f"{TASKS}/{job}")
    assert response.status_code == 200
    return response.json()["approvals"][0]


async def test_web_access_never_silently_grants_control(control):
    c = control
    grant = {"name": "bad", "channels": ["web"], "permissions": ["control"]}
    assert (await c.owner.post(PAIR, json=grant)).status_code == 422
    grant["computer"] = "home"
    assert (await c.owner.post("/client-sessions", json=grant)).status_code == 422
    for extra in ({"channels": ["cli"]}, {"permissions": ["approve"]}):
        assert (await c.owner.post(PAIR, json=grant | extra)).status_code == 422
    c.core.policy.settings.approver_channels = ["cli"]
    grant["permissions"] = ["results", "control", "approve"]
    assert (await c.owner.post(PAIR, json=grant)).status_code == 403
    await authorize(c, permissions=["results"])
    assert (await launch(c)).status_code == 403
    assert (await c.phone.get(API + "/agents")).status_code == 403
    assert (await c.owner.post(TASKS, json={})).status_code == 404
    assert not c.agent.sent


async def test_start_reconcile_and_continue_with_fresh_job_only(control, monkeypatch):
    stamp = datetime(2026, 12, 29, tzinfo=UTC)
    monkeypatch.setattr("acp_gateway.storage.db.utcnow", lambda: stamp)
    ids = iter(["ffffffffff", "1111111111", "0000000000"])
    monkeypatch.setattr("acp_gateway.core.gateway._new_job_id", lambda: next(ids))
    c = control
    await authorize(c)
    assert (await c.phone.get(API + "/agents")).json()["agents"] == ["home/codex"]
    assert (await launch(c, agent="other/codex", n=90)).status_code == 404
    assert (await launch(c, agent="codex", n=91)).status_code == 404
    assert (await launch(c, text="  ", n=92)).status_code == 422
    response = await launch(c)
    assert response.status_code == 200
    first = response.json()["job_id"]
    assert (await c.core.wait(first, 1)).answer == "hello"
    assert (await launch(c)).json() == response.json()
    assert (await launch(c, text="different")).status_code == 409
    operation = await c.phone.get(API + "/operations/" + op(1)["request_id"])
    assert operation.json() == response.json() and "hello" not in operation.text
    result = await c.phone.post(f"{TASKS}/{first}/continue", json=op(2, prompt="second"))
    second = result.json()["job_id"]
    assert (await c.core.wait(second, 1)).answer == "second"
    assert c.agent.sent == [("native-1", "hello"), ("native-1", "second")]
    stale = await c.phone.post(f"{TASKS}/{first}/continue", json=op(3, prompt="stale"))
    assert stale.status_code == 409
    assert not (await c.phone.get(f"{TASKS}/{first}")).json()["can_continue"]
    assert (await c.phone.get(f"{TASKS}/{second}")).json()["can_continue"]
    c.computer["connected"] = False
    assert (await launch(c, n=4)).status_code == 404
    assert len(c.agent.sent) == 2


async def test_simultaneous_send_and_revoke_while_opening(control):
    c = control
    device = await authorize(c)
    c.agent.start.clear()
    pending = asyncio.create_task(launch(c))
    async with asyncio.timeout(2):
        await c.agent.opening.wait()
    assert (await launch(c)).status_code == 202
    assert (await c.phone.get(API + "/operations/" + op(1)["request_id"])).status_code == 202
    assert (await c.owner.delete("/client-sessions/" + device)).status_code == 204
    c.agent.start.set()
    assert (await pending).status_code == 401
    assert not c.agent.sent and c.agent.created == 1
    assert c.core.store.job_history("web", device + "." + op(1)["request_id"]) == []


async def test_cancel_only_the_issuing_device_job(control):
    c = control
    await authorize(c)
    await authorize(c, c.other)
    job = (await launch(c, "wait")).json()["job_id"]
    assert (await c.other.get(f"/api/v1/tasks/{job}")).status_code == 200
    assert (await c.other.get(f"{TASKS}/{job}")).status_code == 404
    assert (await c.other.post(f"{TASKS}/{job}/cancel", json=op(2))).status_code == 404
    assert not c.agent.stop.is_set()
    c.core.policy.settings.allow_cancel = False
    assert (await c.phone.post(f"{TASKS}/{job}/cancel", json=op(3))).status_code == 403
    c.core.policy.settings.allow_cancel = True
    response = await c.phone.post(f"{TASKS}/{job}/cancel", json=op(4))
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert (await c.phone.post(f"{TASKS}/{job}/cancel", json=op(4))).json() == response.json()
    assert c.core.job(job).status == JobStatus.CANCELLED


@pytest.mark.parametrize(("choice", "answer"), [("allow_once", "yes"), ("reject_once", "no")])
async def test_decisions_are_scoped_single_use_and_audited(control, choice, answer):
    c = control
    device = await authorize(c)
    await authorize(c, c.other)
    job = (await launch(c, "ask")).json()["job_id"]
    approval = await wait_approval(c, job)
    assert json.loads(approval["input_text"]) == {"path": "file.txt"}
    assert set(approval["choices"]) == {"allow_once", "reject_once"}
    assert "native-" not in str(approval)
    payload = op(2, approval_id=approval["id"], decision=choice)
    route = f"{TASKS}/{job}/decide"
    assert (await c.other.post(route, json=payload)).status_code == 404
    assert (
        await c.phone.post(route, json=payload | {"decision": "allow_always"})
    ).status_code == 422
    assert (await c.phone.post(route, json=payload)).status_code == 200
    assert (await c.phone.post(route, json=payload | op(3))).status_code == 409
    assert (await c.core.wait(job, 1)).answer == answer
    (audit,) = c.core.store.approval_audit(job)
    assert audit.decided_channel == "web" and audit.actor == "web:" + device


async def test_incomplete_disclosure_cannot_be_approved(control):
    c = control
    await authorize(c)
    job = (await launch(c, "sensitive")).json()["job_id"]
    approval = await wait_approval(c, job)
    assert "secret-fixture" not in str(approval) and approval["choices"] == ["reject_once"]
    route = f"{TASKS}/{job}/decide"
    for n, decision, expected in [(2, "allow_once", 403), (3, "reject_once", 200)]:
        assert (
            await c.phone.post(route, json=op(n, approval_id=approval["id"], decision=decision))
        ).status_code == expected
    assert (await c.core.wait(job, 1)).answer == "no"


async def test_web_does_not_subscribe_to_cli_or_another_devices_approvals(control):
    c = control
    await authorize(c)
    await c.phone.get(API + "/agents")
    await authorize(c, c.other, permissions=["control", "results"])
    job = (await launch(c, "ask", phone=c.other)).json()["job_id"]
    assert (await c.core.wait(job, 1)).answer == "no"
    cli = await c.core.ask(Conversation("cli", "private", "home/codex"), "ask", wait=1)
    assert cli.answer == "no"
    assert (await c.phone.get(f"{TASKS}/{cli.id}")).status_code == 404
    assert c.core.approvals.pending_count == 0


async def test_no_retry_of_uncertain_operation_and_no_outcome_leak(control, monkeypatch):
    c = control
    await authorize(c)
    real_submit = c.core.submit

    async def lost_response(*args, **kwargs):
        await real_submit(*args, **kwargs)
        raise TimeoutError("do not expose internal paths")

    monkeypatch.setattr(c.core, "submit", lost_response)
    for _ in range(2):
        response = await launch(c)
        assert response.status_code == 409 and "paths" not in response.text
    await asyncio.sleep(0.01)
    assert len(c.agent.sent) == 1
    result = await c.phone.get(API + "/operations/" + op(1)["request_id"])
    assert result.status_code == 409 and "unknown" in result.text


async def test_two_tabs_cannot_continue_the_same_turn_twice(control):
    c = control
    await authorize(c)
    first = (await launch(c)).json()["job_id"]
    await c.core.wait(first, 1)
    replies = await asyncio.gather(
        *[c.phone.post(f"{TASKS}/{first}/continue", json=op(n, prompt="update")) for n in (2, 3)]
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    await c.core.wait(next(r.json()["job_id"] for r in replies if r.status_code == 200), 1)
    assert c.agent.sent == [("native-1", "hello"), ("native-1", "update")]


async def test_request_budget_does_not_evict_a_live_receipt(control, monkeypatch):
    c = control
    monkeypatch.setattr("acp_gateway.api.web_actions._MAX_OPERATIONS", 1)
    await authorize(c)
    first = await launch(c)
    assert (await launch(c, n=2)).status_code == 429
    assert (await launch(c)).json() == first.json()
    await c.core.wait(first.json()["job_id"], 1)
    assert len(c.agent.sent) == 1


async def test_new_task_rejects_bad_origin_oversize_and_foreign_session(control):
    c = control
    await authorize(c)
    body = op(1, prompt="go", agent=ADDRESS)
    assert (
        await c.phone.post(TASKS, headers={"Origin": "https://other.example.org"}, json=body)
    ).status_code == 403
    assert (await c.phone.post(TASKS, json=body | {"session_id": "x"})).status_code == 422
    assert (await launch(c, "x" * 33_000)).status_code == 413
    assert (await launch(c, "x" * 6001)).status_code == 422
    assert not c.agent.sent
    c.core.policy.settings.allow_new_sessions = False
    assert (await launch(c)).status_code == 403
    assert c.agent.created == 0


async def test_old_tabs_cannot_act_under_a_replaced_browser_session(control):
    c = control
    old = await authorize(c)
    assert (await c.phone.post("/logout", json={})).status_code == 204
    new = await authorize(c)
    assert new != old
    body = op(1, prompt="pending", agent=ADDRESS)
    assert (await c.phone.post(TASKS, headers={"X-ACP-Device": old}, json=body)).status_code == 401
    assert (await c.phone.get("/api/v1/tasks", headers={"X-ACP-Device": old})).status_code == 401
    assert (
        await c.phone.post("/logout", headers={"X-ACP-Device": old}, json={})
    ).status_code == 401
    assert (await c.phone.get("/api/v1/me")).json()["id"] == new
    assert not c.agent.sent


async def test_exact_display_of_large_numeric_approval_id(control):
    await authorize(control)
    job = (await launch(control, "large-id")).json()["job_id"]
    approval = await wait_approval(control, job)
    assert approval["kind"] == "read"
    assert '"record": 9007199254740993' in approval["input_text"]
    assert "raw_input" not in approval and "allow_once" in approval["choices"]
    await control.core.cancel_job(job)
