"""Exercise the actual ASGI boundary using in-memory transports and private fixtures."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.core import GatewayCore, JobFinished
from acp_gateway.log import redact_text
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Conversation, JobStatus, Store

ADMIN = "local-admin-test"
ROOT = "/api/v1"


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def api(tmp_path):
    store = Store.open(":memory:")
    pairing = PairingService(store, boundary=tmp_path / "pairing-boundary.json")
    pairing.bootstrap([7, 9])
    core = GatewayCore(
        store, {}, computer_aliases={"desk.example.org": "home", "lab.example.org": "work"}
    )
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(core, cli, SecretStr(ADMIN), pairing=pairing, allowed_telegram=(7, 8))
    app.state.dispatcher = SimpleNamespace(
        status=lambda: [
            {
                "computer_id": "home",
                "display_name": "Home",
                "connected": True,
                "enabled": True,
                "advertised_agents": ["codex"],
                "epoch": "private-epoch",
                "close_code": 123,
            },
            {
                "computer_id": "work",
                "display_name": "Work",
                "connected": False,
                "enabled": False,
                "advertised_agents": [],
                "agents": ["old"],
            },
        ]
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://127.0.0.1", headers=auth(ADMIN)
        ) as client,
    ):
        for job, channel, key, agent in (
            ("aaa", "cli", "private-thread", "home/codex"),
            ("bbb", "telegram", "7", "home/codex"),
            ("ccc", "telegram", "8", "home/codex"),
            ("ddd", "telegram", "9", "home/codex"),
            ("eee", "mcp", "secret-key", "work/fox"),
            ("fff", "cli", "other", "work/fox"),
        ):
            s = store.add_session(Conversation(channel, key, agent), f"native-{job}", "/private")
            store.add_job(job, s.id, prompt="Private prompt", context={"cwd": "/private"})
            if job != "fff":
                store.finish_job(job, JobStatus.COMPLETED, answer="Test answer token=hidden")
        yield client, app, core
    store.close()


async def grant(client, **kwargs):
    response = await client.post("/client-sessions", json={"name": "Terminal", **kwargs})
    assert response.status_code == 201, response.text
    data = response.json()
    return data["device"], auth(data["token"])


async def test_device_is_separate_from_admin_and_mcp_and_never_appears_in_lists(api):
    client, app, core = api
    device, headers = await grant(client)
    assert device["channels"] == ["cli"] and device["permissions"] == []
    token = headers["Authorization"].split()[1]
    assert token not in redact_text(f"lost {token}")
    assert token not in repr(app.state.client_devices.__dict__)
    listed = await client.get("/client-sessions")
    assert listed.json() == {"devices": [device]} and token not in listed.text
    assert (await client.get(ROOT + "/me", headers=headers)).json() == device
    for url in (
        "/health",
        "/jobs",
        "/client-sessions",
        "/api/v10/tasks",
        "/approvals",
        "/maintenance",
    ):
        assert (await client.get(url, headers=headers)).status_code == 401
    assert (
        await client.post("/client-sessions", headers=headers, json={"name": "New"})
    ).status_code == 401
    for invalid in (ADMIN, "mcp-test-credential", "", token[:-1] + "+", token + "x"):
        response = await client.get(ROOT + "/tasks", headers=auth(invalid))
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
    assert (await client.get(ROOT + "/me", params={"token": token})).status_code == 401
    assert not core.channels["cli"].connected


async def test_private_grants_scope_every_read_and_cursor(api):
    client, _, core = api
    device, headers = await grant(client, channels=["cli", "telegram"], computer="home")
    assert device["computer"] == "home"
    response = await client.get(ROOT + "/tasks", params={"limit": 1}, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert [r["id"] for r in body["tasks"]] == ["bbb"] and body["next_before"] == "bbb"
    assert not any(
        w in response.text
        for w in (
            "private",
            "Private",
            "answer",
            "native-",
            "telegram_ids",
            "prompt",
            "conversation_key",
        )
    )
    page2 = await client.get(ROOT + "/tasks", headers=headers, params={"before": "bbb"})
    assert [r["id"] for r in page2.json()["tasks"]] == ["aaa"]
    assert (await client.get(ROOT + "/tasks/bbb", headers=headers)).json() == body["tasks"][0]
    assert (await client.get(ROOT + "/tasks/bbb/result", headers=headers)).status_code == 403
    for jid in ("ccc", "ddd", "eee", "fff", "missing"):
        assert (await client.get(ROOT + "/tasks/" + jid, headers=headers)).status_code == 404
        assert (
            await client.get(ROOT + "/tasks", headers=headers, params={"before": jid})
        ).status_code == 404
    assert (await client.get(ROOT + "/tasks", headers=headers, params={"channel": "mcp"})).json()[
        "tasks"
    ] == []
    assert (await client.get(ROOT + "/nodes", headers=headers)).status_code == 403
    assert core.store.job("fff").status == JobStatus.RUNNING


async def test_results_and_node_inventory_are_opt_in_and_sanitized(api):
    client, _, core = api
    _, headers = await grant(
        client, channels=["mcp", "cli"], permissions=["results", "nodes"], computer="work"
    )
    before = core.store._conn.total_changes
    assert (await client.get(ROOT + "/tasks/aaa/result", headers=headers)).status_code == 404
    assert (await client.get(ROOT + "/tasks/fff/result", headers=headers)).status_code == 409
    ans = await client.get(ROOT + "/tasks/eee/result", headers=headers)
    assert ans.json() == {
        "id": "eee",
        "answer": "Test answer token=***",
        "prompt": "Private prompt",
        "status": "completed",
    }
    assert core.store._conn.total_changes == before
    nodes = await client.get(ROOT + "/nodes", headers=headers)
    assert [n["id"] for n in nodes.json()["nodes"]] == ["work"]
    assert nodes.json()["nodes"][0]["status"] == "disabled"
    assert "private-epoch" not in nodes.text and "old" not in nodes.text
    assert (await client.post(ROOT + "/tasks/fff/cancel", headers=headers)).status_code == 404


async def test_authority_cannot_expand_after_issue_and_removed_owner_loses_access(api):
    client, _, core = api
    _, headers = await grant(client, channels=["telegram"], permissions=["results"])

    def change(ids):
        core.store._conn.execute("UPDATE pairing_owner SET telegram_ids=?", (json.dumps(ids),))

    change([7, 8])
    assert (await client.get(ROOT + "/tasks/ccc", headers=headers)).status_code == 404
    change([8])
    assert (await client.get(ROOT + "/tasks/bbb/result", headers=headers)).status_code == 401
    change([7])
    assert (await client.get(ROOT + "/tasks/bbb", headers=headers)).status_code == 401
    change([])
    response = await client.post(
        "/client-sessions", json={"name": "Reader", "channels": ["telegram"]}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "opts",
    [
        {"name": ""},
        {"name": "foo\nbar"},
        {"name": "\u202eabc"},
        {"name": "  "},
        {"ttl_minutes": 0},
        {"ttl_minutes": 61},
        {"ttl_minutes": True},
        {"channels": []},
        {"channels": ["mcp", "mcp"]},
        {"channels": ["owner"]},
        {"actor": "malicious"},
        {"permissions": ["admin"]},
        {"computer": "home*"},
        {"computer": "/../pc"},
    ],
)
async def test_invalid_grants_never_echo_inputs(api, opts):
    client, _, _ = api
    r = await client.post("/client-sessions", json={"name": "Reader", **opts})
    assert r.status_code == 422
    assert "malicious" not in r.text and "/../pc" not in r.text
    assert (await client.get("/client-sessions")).json() == {"devices": []}


async def test_revoke_expiry_capacity_and_rate_limit(api):
    client, app, _ = api
    devices = app.state.client_devices
    now = [100]
    devices.clock = lambda: now[0]
    device, headers = await grant(client, ttl_minutes=1)
    assert (
        await client.delete("/client-sessions/" + device["id"], headers=headers)
    ).status_code == 401
    assert (await client.delete("/client-sessions/" + device["id"])).status_code == 204
    assert (await client.get(ROOT + "/me", headers=headers)).status_code == 401
    devices.capacity = 1
    _, headers = await grant(client, ttl_minutes=1)
    assert (await client.post("/client-sessions", json={"name": "Busy"})).status_code == 429
    devices.authenticate(headers["Authorization"].encode()).limiter.settings.work_requests = 1
    assert (await client.get(ROOT + "/tasks", headers=headers)).status_code == 200
    assert (await client.get(ROOT + "/tasks", headers=headers)).status_code == 429
    now[0] += 60
    assert (await client.get(ROOT + "/me", headers=headers)).status_code == 401
    assert (await client.get("/client-sessions")).json() == {"devices": []}


@pytest.mark.parametrize(
    "extra",
    [
        [(b"host", b"outside.example")],
        [(b"authorization", b"Bearer guess")],
        [(b"origin", b"https://example.net")],
        [(b"x-forwarded-for", b"10.0.0.1")],
        [(b"forwarded", b"for=10.1.2.3")],
    ],
)
async def test_devices_reject_ambiguous_proxy_and_browser_requests(api, extra):
    client, _, _ = api
    _, headers = await grant(client)
    for endpoint, method, credential in [
        (ROOT + "/me", "GET", headers["Authorization"]),
        ("/client-sessions", "GET", "Bearer " + ADMIN),
    ]:
        r = await client.send(
            httpx.Request(
                method,
                "http://127.0.0.1" + endpoint,
                headers=[(b"host", b"127.0.0.1"), (b"authorization", credential.encode()), *extra],
            )
        )
        assert r.status_code in {400, 401, 403} and r.headers["cache-control"] == "no-store"


async def test_client_contract_is_independent_and_filters_are_strict(api):
    client, _, _ = api
    _, headers = await grant(client)
    api_doc = await client.get(ROOT + "/openapi.json", headers=headers)
    assert api_doc.status_code == 200
    spec = api_doc.json()
    assert spec["info"]["version"].startswith("1.")
    assert all(url.startswith(ROOT + "/") for url in spec["paths"])
    assert all(
        ROOT + url in spec["paths"]
        for url in ("/tasks", "/tasks/{job_id}/result", "/me", "/events")
    )
    assert spec["paths"][ROOT + "/tasks"]["get"]["security"]
    assert spec["paths"][ROOT + "/tasks"]["get"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    assert (await client.get("/openapi.json")).status_code == 404
    for params in (
        {"limit": 51},
        {"status": "ok"},
        {"agent": "../secret"},
        {"before": "?"},
        {"telegram_ids": "8"},
        [("channel", "cli"), ("channel", "telegram")],
    ):
        r = await client.get(ROOT + "/tasks", params=params, headers=headers)
        assert r.status_code == 422
        assert "../secret" not in r.text and "telegram_ids" not in r.text


async def test_revocation_closes_event_stream_without_private_payload(api):
    client, app, core = api
    device, headers = await grant(client, channels=["telegram"])
    sent = asyncio.Queue()
    pending = asyncio.Queue()
    pending.put_nowait({"type": "http.request", "body": b""})
    url = ROOT + "/events"
    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "http_version": "1.1",
        "path": url,
        "raw_path": url.encode(),
        "root_path": "",
        "query_string": b"",
        "client": ("127.0.0.1", 4455),
        "server": ("127.0.0.1", 80),
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"authorization", headers["Authorization"].encode()),
            (b"last-event-id", b"not-trusted"),
        ],
    }
    original = core.bus.subscriber_count

    async def read():
        return await asyncio.wait_for(sent.get(), 2)

    task = asyncio.create_task(app(scope, pending.get, sent.put))
    try:
        assert (await read())["status"] == 200
        assert (await read())["body"] == b'event: refresh\ndata: {"reason":"snapshot"}\n\n'
        assert core.bus.subscriber_count == original + 1
        for jid in ("ccc", "aaa", "fff"):
            job = core.store.job(jid)
            core.bus.publish(JobFinished(job.conversation, job))
        await asyncio.sleep(0)
        assert sent.empty()
        job = core.store.job("bbb")
        core.bus.publish(JobFinished(job.conversation, job))
        assert (await read())["body"] == b'event: refresh\ndata: {"reason":"changed"}\n\n'
        from acp_gateway.core.bus import DeliveryChanged

        core.bus.publish(DeliveryChanged(job.conversation))
        assert (await read())["body"] == b'event: refresh\ndata: {"reason":"changed"}\n\n'
        await client.delete("/client-sessions/" + device["id"])
        assert (await read())["body"] == b""
        await asyncio.wait_for(task, 2)
        assert core.bus.subscriber_count == original
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_reject_remote_peer_and_withhold_session_on_shutdown(api):
    client, app, _ = api
    _, headers = await grant(client)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("192.0.2.11", 4000)), base_url="http://localhost"
    ) as remote:
        for path, h in ((ROOT + "/tasks", headers), ("/client-sessions", auth(ADMIN))):
            assert (await remote.get(path, headers=h)).status_code == 403
    app.state.client_devices.close()
    assert (await client.get(ROOT + "/tasks", headers=headers)).status_code == 401


async def test_device_rechecked_after_slow_request_and_bounded_body(api):
    client, app, _ = api
    device, headers = await grant(client)
    too_large = await client.request("GET", ROOT + "/tasks", headers=headers, content=b" " * 8193)
    assert too_large.status_code == 413
    assert (
        await client.get(ROOT + "/tasks", params={"agent": "x" * 2049}, headers=headers)
    ).status_code == 414

    async def content():
        yield b" "
        assert app.state.client_devices.revoke(device["id"])
        yield b" "

    r = await client.request("GET", ROOT + "/tasks", headers=headers, content=content())
    assert r.status_code == 401 and r.headers["cache-control"] == "no-store"


async def test_device_token_never_navigates_out_of_client_surface(api):
    client, _, _ = api
    _, headers = await grant(client, permissions=["nodes"])
    for url in (
        "/api/v1/health",
        "/api/v1/client-sessions",
        "/api/v1/%2e%2e/%2e%2e/health",
        "/api/v1//jobs",
        "/api/v1/tasks/",
    ):
        response = await client.get(url, headers=headers)
        assert response.status_code in {401, 404}
        assert "location" not in response.headers


async def test_named_grant_is_canonical_and_filters_never_widen_or_disclose_mappings(api):
    client, _, _ = api
    device, headers = await grant(client, computer="Desk.Example.Org", permissions=["nodes"])
    assert device["computer"] == "home"
    nodes = (await client.get(ROOT + "/nodes", headers=headers)).json()["nodes"]
    assert len(nodes) == 1 and nodes[0]["aliases"] == ["desk.example.org"]
    for filters in ({"agent": "DESK.example.ORG/codex"}, {"computer": "desk.example.org"}):
        visible = await client.get(ROOT + "/tasks", headers=headers, params=filters)
        assert [row["agent"] for row in visible.json()["tasks"]] == ["home/codex"]
    for name in ("lab.example.org", "missing.example.org"):
        hidden = await client.get(ROOT + "/tasks", headers=headers, params={"computer": name})
        assert hidden.status_code == 200 and hidden.json() == {"tasks": [], "next_before": None}
    invalid = await client.post(
        "/client-sessions", json={"name": "local", "computer": "bad.example.org"}
    )
    assert invalid.status_code == 422 and "bad.example.org" not in invalid.text


async def test_attention_only_exposes_waiting_state_and_cannot_decide(api):
    from acp_gateway.agents import PermissionOption, PermissionRequest

    client, app, core = api
    _, headers = await grant(client)
    _, limited = await grant(client, computer="home")
    route = ROOT + "/tasks?attention=true"
    get = await client.get(route, headers=headers)
    assert get.status_code == 200 and not get.json()["tasks"]
    assert not app.state.cli.connected
    lease = app.state.cli.attach("owner")
    request = PermissionRequest(
        "private-session",
        "secret-tool",
        "private title",
        "execute",
        {"path": "/private"},
        (PermissionOption("reject_once", "reject_once", "reject_once"),),
    )
    job = core.store.job("fff")
    pending = asyncio.create_task(core.approvals.request(job.conversation, job.id, request))
    try:
        await asyncio.sleep(0)
        (approval,) = core.pending_approvals("cli")
        response = await client.get(route, headers=headers)
        (task,) = response.json()["tasks"]
        assert task["id"] == "fff" and task["needs_approval"] is True
        assert approval.id not in response.text and "private" not in response.text
        assert (await client.get(route, headers=limited)).json()["tasks"] == []
        assert (await client.get(ROOT + "/tasks/fff", headers=headers)).json() == task
        assert (
            await client.post(ROOT + "/approvals/" + approval.id, headers=headers)
        ).status_code == 404
        assert not pending.done()
        app.state.cli.detach(lease)
        lease = app.state.cli.attach("owner")
        # A new owner connection must not inherit a closed human session's decisions.
        assert core.pending_approvals("cli") == []
        from acp_gateway.core import PolicyDenied

        with pytest.raises(PolicyDenied):
            core.resolve_approval(approval.id, "reject_once", channel="cli", actor="owner")
        detail = (await client.get(ROOT + "/tasks/fff", headers=headers)).json()
        assert detail["approval_windows"][0]["channels"] == []
    finally:
        core.approvals.cancel_job(job.id)
        app.state.cli.detach(lease)
        await asyncio.wait_for(pending, 2)
    assert not (await client.get(route, headers=headers)).json()["tasks"]
    assert not app.state.cli.connected


async def test_sse_coalesces_bursts_and_revocation_interrupts_the_delay(api):
    from acp_gateway.api.clients import _events

    client, app, core = api
    device, _ = await grant(client)
    devices = app.state.client_devices
    (grant_state,) = devices.list_active()
    events = _events(core.bus, devices, grant_state)
    job = core.store.job("aaa")
    assert "snapshot" in await anext(events)
    core.bus.publish(JobFinished(job.conversation, job))
    assert "changed" in await anext(events)
    for _ in range(50):
        core.bus.publish(JobFinished(job.conversation, job))
    following = asyncio.create_task(anext(events, None))
    await asyncio.sleep(0.03)
    assert not following.done()
    devices.revoke(device["id"])
    assert await asyncio.wait_for(following, 0.5) is None
    assert not grant_state.streams


async def test_two_watches_leave_headroom_for_other_reads_under_continuous_change(api, monkeypatch):
    """Advance the SSE timers deterministically, without patching the event loop's clock."""
    from acp_gateway.api import clients
    from acp_gateway.core import rate_limits

    client, app, core = api
    devices = app.state.client_devices
    now = [0.0]
    devices.clock = lambda: now[0]
    monkeypatch.setattr(rate_limits, "time", SimpleNamespace(monotonic=devices.clock))

    async def fast_forward(coro, timeout):
        if timeout < 5:
            coro.close()
            now[0] += timeout
            raise TimeoutError
        return await asyncio.wait_for(coro, 1)

    monkeypatch.setattr(clients, "asyncio", SimpleNamespace(wait_for=fast_forward))
    _, headers = await grant(client)
    (device,) = devices.list_active()
    watchers = [clients._events(core.bus, devices, device) for _ in range(2)]
    job = core.store.job("aaa")
    try:
        for stream in watchers:
            device.limiter.check("requests")  # GET /events
            assert "snapshot" in await anext(stream)
            assert (await client.get(ROOT + "/tasks", headers=headers)).status_code == 200
        third = clients._events(core.bus, devices, device)
        assert await anext(third, None) is None
        rounds = 0
        while now[0] < 59:
            core.bus.publish(JobFinished(job.conversation, job))
            for stream in watchers:
                assert "changed" in await anext(stream)
                assert (await client.get(ROOT + "/tasks", headers=headers)).status_code == 200
            rounds += 1
            assert rounds < 60
        assert rounds >= 30
    finally:
        for stream in watchers:
            await stream.aclose()
    assert not device.streams


async def test_routes_hide_non_visible_relays_epochs_and_disabled_scopes(api):
    client, app, _ = api
    home, work = app.state.dispatcher.status()
    home.update(
        route={"via": ["mini", "not_visible"], "unavailable": 2, "order_reason": "faster"},
        connected_at="2026-12-29T04:12:00+00:00",
        latency_ms=19,
        parked_streams=0,
    )
    work.update(
        route={"via": ["mini"], "unavailable": 1},
        disconnected_at="2026-12-29T03:12:00+00:00",
        latency_ms=12,
        parked_streams=1,
    )
    mini = dict(
        home, computer_id="mini", display_name="Private Mini", route={"via": [], "unavailable": 0}
    )
    mini.update(role="relay", advertised_agents=[])
    work["role"] = "relay"
    app.state.dispatcher.status = lambda: [home, work, mini]
    _, limited = await grant(client, computer="home", permissions=["nodes"])
    r = await client.get(ROOT + "/nodes", headers=limited)
    assert r.status_code == 200
    assert "mini" not in r.text and "not_visible" not in r.text and "private-epoch" not in r.text
    (item,) = r.json()["nodes"]
    assert item["link"] == {
        "via": [None, None],
        "unavailable": 2,
        "latency_ms": 19,
        "recovering": False,
        "since": "2026-12-29T04:12:00Z",
    }
    _, all_nodes = await grant(client, permissions=["nodes"])
    r = await client.get(ROOT + "/nodes", headers=all_nodes)
    assert "not_visible" not in r.text
    one, two, three = r.json()["nodes"]
    assert one["link"]["via"] == ["mini", None]
    assert "order_reason" not in one["link"]
    home["route"] = {"via": ["mini"], "unavailable": 1, "order_reason": "available"}
    assert "order_reason" not in (await client.get(ROOT + "/nodes", headers=limited)).text
    r = await client.get(ROOT + "/nodes", headers=all_nodes)
    assert r.json()["nodes"][0]["link"]["order_reason"] == "available"
    assert two.get("link") is None
    assert three["link"]["via"] == []
    assert three["role"] == "relay" and not three["agents"]
    assert "role" not in two and "role" not in one
    home.update(connected=False, disconnected_at="2026-12-29T05:10:22+00:00", parked_streams=1)
    previous = (await client.get(ROOT + "/nodes", headers=limited)).json()["nodes"][0]
    assert previous["status"] == "offline" and previous["link"]["recovering"]
    assert previous["link"]["since"] == "2026-12-29T05:10:22Z"
    assert previous["link"]["latency_ms"] is None
    assert previous["agents"] == []
    home["route"] = None
    legacy = (await client.get(ROOT + "/nodes", headers=limited)).json()["nodes"][0]
    assert legacy["link"]["via"] is None and legacy["link"]["unavailable"] is None


async def test_timeline_uses_metadata_grant_and_hides_routes_and_private_data(api):
    client, _, core = api
    _, headers = await grant(client, channels=["cli", "telegram"], computer="home")
    for job in ("aaa", "bbb"):
        response = await client.get(f"{ROOT}/tasks/{job}/timeline", headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert [e["kind"] for e in response.json()["events"]] == [
            "accepted",
            "turn_completed",
            "result_saved",
        ]
        assert not any(
            word in response.text for word in ("Private", "hidden", "native-", "hops", "answer")
        )
    for job in ("ccc", "ddd", "eee", "fff", "missing"):
        response = await client.get(f"{ROOT}/tasks/{job}/timeline", headers=headers)
        assert response.status_code == 404 and response.json() == {"detail": "task not found"}
    core.store.activity.link("fff", "relay_queued", 2)
    url = f"{ROOT}/tasks/fff/timeline"
    _, basic = await grant(client, computer="work")
    device, nodes = await grant(client, computer="work", permissions=["nodes"])
    assert "hops" not in (await client.get(url, headers=basic)).text
    response = await client.get(url, headers=nodes)
    assert response.json()["events"][-1]["hops"] == 2
    assert (await client.delete("/client-sessions/" + device["id"])).status_code == 204
    assert (await client.get(url, headers=nodes)).status_code == 401
    assert core.store.job("fff").status == JobStatus.RUNNING


async def test_recovered_result_is_scoped_separately_from_status_and_delivery(api):
    from acp_gateway.api.clients import _events
    from acp_gateway.core.bus import ResultRecovered
    from fakes.receipts import recovered

    client, app, core = api
    jid = recovered(core.store, "cli", "private-thread", "home/codex")
    _, basic = await grant(client, computer="home")
    _, reader = await grant(client, computer="home", permissions=["results"])
    _, other = await grant(client, computer="work", permissions=["results"])
    route = ROOT + "/tasks/" + jid
    meta = await client.get(route, headers=basic)
    assert meta.json()["recovered_at"] and meta.json()["status"] == "interrupted"
    assert "answer from PC" not in meta.text and "internal-" not in meta.text
    assert (await client.get(route + "/result", headers=basic)).status_code == 403
    assert (await client.get(route + "/result", headers=other)).status_code == 404
    assert (await client.get(route + "/timeline", headers=other)).status_code == 404
    result = await client.get(route + "/result", headers=reader)
    assert result.json()["answer"] == "answer from PC" and result.json()["recovered_at"]
    assert "internal-" not in result.text
    assert (await client.get("/jobs/" + jid)).json()["recovered"]
    devices = app.state.client_devices
    grant_state = devices.authenticate(basic["Authorization"].encode())
    events = _events(core.bus, devices, grant_state)
    try:
        assert "snapshot" in await anext(events)
        core.bus.publish(ResultRecovered(core.job("fff").conversation))
        core.bus.publish(ResultRecovered(core.job(jid).conversation))
        hint = await asyncio.wait_for(anext(events), 2)
        assert "changed" in hint and "answer" not in hint and jid not in hint
    finally:
        await events.aclose()


async def test_mesh_status_never_lists_paths_or_pins_outside_the_grant(api):
    client, app, _ = api
    home, work = app.state.dispatcher.status()
    mini = dict(home, computer_id="mini", display_name="Private Mini")
    when = "2026-12-29T04:12:00Z"
    check = {
        "result": "auth-required",
        "elapsed_ms": 20,
        "checked_at": when,
        "stale": False,
        "hop": None,
    }
    report = {
        "certificate": when,
        "active": 1,
        "capacity": 8,
        "reported_at": when,
        "stale": False,
        "refused_at": None,
        "busy_at": when,
        "neighbors": [
            {"node": node, "certificate": when} for node in ("mini", "work", "private_leaf")
        ],
        "probes": [
            dict(check, via=via) for via in ([], ["mini"], ["mini", "work"], ["private_leaf"])
        ],
        "fingerprint": "do-not-export",
    }
    home.update(health=report, last_overflow_at=when)
    work.update(health=report, last_overflow_at=when)
    app.state.dispatcher.status = lambda: [home, work, mini]
    _, limited = await grant(client, computer="home", permissions=["nodes"])
    _, full = await grant(client, permissions=["nodes"])
    response = await client.get(ROOT + "/nodes", headers=limited)
    node = response.json()["nodes"][0]
    assert node["link"]["last_overflow_at"] == when
    assert node["link"]["health"]["neighbors"] == []
    assert [p["via"] for p in node["link"]["health"]["probes"]] == [[]]
    assert all(value not in response.text for value in ("mini", "private_leaf", "do-not-export"))
    response = await client.get(ROOT + "/nodes", headers=full)
    first, disabled, legacy = response.json()["nodes"]
    assert disabled.get("link") is None and "health" not in legacy["link"]
    data = first["link"]["health"]
    assert [p["via"] for p in data["probes"]] == [[], ["mini"]]
    assert [n["node"] for n in data["neighbors"]] == ["mini"]
    assert "private_leaf" not in response.text and "do-not-export" not in response.text
    assert len(report["probes"]) == 4


async def test_review_handoff_future_approval_adapter_cannot_break_client_v1(api):
    from acp_gateway.agents import PermissionOption, PermissionRequest

    client, _, core = api
    _, headers = await grant(client)

    class FutureHuman(CliChannel):
        name = "desk"

    other = FutureHuman()
    core.add_channel(other)
    core.policy.settings.approver_channels.append("desk")
    await other.start(core)
    other.attach("user")
    req = PermissionRequest(
        "sid", "t", "read", "read", {}, (PermissionOption("reject", "No", "reject_once"),)
    )
    job = core.store.job("fff")
    pending = asyncio.create_task(core.approvals.request(job.conversation, job.id, req))
    try:
        await asyncio.sleep(0)
        assert core.pending_approvals("desk")
        result = await client.get(ROOT + "/tasks?attention=true", headers=headers)
        (task,) = result.json()["tasks"]
        assert task["needs_approval"] and task["approval_windows"][0]["channels"] == []
        assert (await client.get(ROOT + "/tasks/fff", headers=headers)).json() == task
    finally:
        core.approvals.cancel_job(job.id)
        await pending
        await other.stop()
