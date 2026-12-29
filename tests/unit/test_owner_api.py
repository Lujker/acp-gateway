"""Owner authentication and request bounds, without opening network sockets."""

import json

import httpx
import pytest
from pydantic import SecretStr

from acp_gateway.agents.events import MessageChunk
from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.config import AgentProfile, AppConfig, SecretStore, Settings
from acp_gateway.core import GatewayCore, JobFinished, JobProgress, PolicyDenied
from acp_gateway.daemon import configured_app, owner_token
from acp_gateway.storage import Conversation, JobStatus, Store

OWNER = "test-owner-credential"


@pytest.fixture
async def api(tmp_path):
    core = GatewayCore(Store.open(tmp_path / "gateway.db"), {})
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(core, cli, SecretStr(OWNER))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {OWNER}"},
        ) as client,
    ):
        yield client, core, cli


async def test_maintenance_requires_owner_and_keeps_token_out_of_status(api):
    client, core, _ = api
    unauthorized = await client.post(
        "/maintenance/prepare", headers={"Authorization": "Bearer mcp"}
    )
    assert unauthorized.status_code == 401
    assert not core.maintenance_status()["reserved"]
    prepared = await client.post("/maintenance/prepare")
    assert prepared.status_code == 200
    token = prepared.json()["token"]
    assert (await client.post("/maintenance/prepare")).status_code == 409
    for route in ("/maintenance", "/health"):
        response = await client.get(route)
        assert token not in response.text
        state = response.json() if route == "/maintenance" else response.json()["maintenance"]
        assert state["reserved"]
    assert (await client.post("/maintenance/resume", json={"token": "0" * 32})).status_code == 409
    assert (await client.post("/maintenance/resume", json={"token": token})).status_code == 200
    assert not core.maintenance_status()["reserved"]
    assert (await client.post("/maintenance/resume", json={"token": token})).status_code == 409


async def test_owner_can_recover_lost_maintenance_token(api):
    client, core, _ = api
    await client.post("/maintenance/prepare")
    assert (await client.post("/maintenance/resume", json={"force": "yes"})).status_code == 422
    assert core.maintenance_status()["reserved"]
    assert (await client.post("/maintenance/resume", json={"force": True})).status_code == 200


@pytest.mark.parametrize("auth", ["", "Bearer wrong", "Bearer mcp-credential", OWNER])
async def test_owner_authentication_precedes_routes(api, auth):
    client, _, _ = api
    response = await client.get("/health", headers={"Authorization": auth})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert OWNER not in response.text


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "127.0.0.1.evil.example",
        "localhost@evil.example",
        "127.0.0.1/path",
        "localhost:99999",
        "[::1",
        "",
    ],
)
async def test_untrusted_host_is_rejected(api, host):
    client, _, _ = api
    assert (await client.get("/health", headers={"Host": host})).status_code == 400


@pytest.mark.parametrize("host", ["localhost:8765", "127.0.0.1", "[::1]:8765"])
async def test_loopback_health_without_human_lease(api, host):
    client, core, cli = api
    response = await client.get("/health", headers={"Host": host})
    assert response.status_code == 200
    assert response.json()["database"]["schema_version"] == core.store.schema_version
    assert response.json()["channels"] == [{"name": "cli", "connected": False, "can_approve": True}]
    assert not cli.connected
    assert (await client.get("/approvals")).json() == {"approvals": []}
    assert not cli.connected


async def test_request_bounds_and_errors_do_not_echo_input(api):
    client, _, _ = api
    assert (await client.post("/messages", content=b"x" * 700_000)).status_code == 413
    # A prompt within policy fits even when a client escapes it as \uXXXX.
    escaped = json.dumps({"text": "ж" * 50_000, "agent": "missing"})
    response = await client.post(
        "/messages", content=escaped, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 404
    response = await client.post("/messages", json={"text": OWNER, "unexpected": OWNER})
    assert response.status_code == 422
    assert OWNER not in response.text
    response = await client.post(
        "/messages",
        content='{"text":"secret-input", "wait": NaN}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert "secret-input" not in response.text
    assert (await client.get("/jobs/unknown?wait=inf")).status_code == 422
    assert (await client.get("/jobs/unknown")).status_code == 404
    assert (await client.get("/jobs/unknown/events")).status_code == 404
    assert (await client.get("/sessions?agent=missing")).status_code == 404
    assert (await client.get("/openapi.json")).status_code == 404


async def test_computer_diagnostics_require_owner_and_enabled_ingress(api):
    client, _, _ = api
    assert (
        await client.get("/computers", headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    assert (await client.get("/computers")).status_code == 503


async def test_cli_lease_is_live_only_until_detach(api):
    _, _, cli = api
    lease = cli.attach("owner")
    assert cli.connected and cli.actor(lease) == "owner"
    second = cli.attach("another-owner")
    cli.detach(lease)
    assert cli.connected
    with pytest.raises(PolicyDenied):
        cli.actor(lease)
    await cli.stop()
    assert not cli.connected
    with pytest.raises(PolicyDenied):
        cli.actor(second)
    with pytest.raises(PolicyDenied):
        cli.attach("owner")


async def test_component_health_reports_unavailable_and_authenticates_probes(api):
    client, core, cli = api
    assert (await client.get("/health/unknown")).status_code == 404
    response = await client.get("/health/cli")
    assert response.status_code == 503 and response.json()["connected"] is False
    lease = cli.attach("owner")
    assert (await client.get("/health/channels/cli")).status_code == 200
    cli.detach(lease)

    class Agent:
        connected = False
        agent_info = None
        calls = 0

        async def connect(self):
            self.calls += 1
            self.connected = True

        async def close(self):
            pass

    agent = Agent()
    core._agents["work"] = agent
    assert (await client.get("/health/work")).status_code == 503
    assert agent.calls == 0
    assert (
        await client.get("/health/work?check=true", headers={"Authorization": ""})
    ).status_code == 401
    assert agent.calls == 0
    response = await client.get("/health/agents/work?check=true")
    assert response.status_code == 200 and response.json()["connected"] is True
    assert agent.calls == 1


def config(tmp_path, secrets):
    return AppConfig(Settings(data_dir=tmp_path), SecretStore(secrets), None, None)


def test_daemon_requires_separate_owner_credential(tmp_path):
    with pytest.raises(ValueError, match="missing owner API token"):
        owner_token(config(tmp_path, {}))
    with pytest.raises(ValueError, match="must be different"):
        owner_token(config(tmp_path, {"ACPGW_API_TOKEN": OWNER, "ACPGW_MCP_TOKEN": OWNER}))
    profile = AgentProfile(
        alias="work", url="ws://localhost/acp", default_cwd="/work", secret_env="AGENT_WORK_SECRET"
    )
    cfg = AppConfig(
        Settings(agents=[profile]),
        SecretStore({"ACPGW_API_TOKEN": OWNER, "AGENT_WORK_SECRET": OWNER}),
        None,
        None,
    )
    with pytest.raises(ValueError, match="agent credentials must be different"):
        owner_token(cfg)


def test_second_daemon_is_blocked_and_lock_released(tmp_path):
    cfg = config(tmp_path, {"ACPGW_API_TOKEN": OWNER})
    with configured_app(cfg) as app:
        assert app.state.core.store.schema_version == 14
        with pytest.raises(ValueError, match="another gateway daemon"), configured_app(cfg):
            pytest.fail("second daemon acquired the lock")
    with configured_app(cfg):
        pass


async def test_sse_overflow_discards_chunks_before_resync(api):
    _, core, cli = api
    conv = Conversation("cli", "default", "work")
    session = core.store.add_session(conv, "acp1", "/work")
    job = core.store.add_job("stream1", session.id)
    app = create_app(core, cli, SecretStr(OWNER))
    endpoint = next(r.endpoint for r in app.routes if r.path == "/jobs/{job_id}/events")
    response = await endpoint(job.id)
    iterator = response.body_iterator
    assert "event: snapshot" in await anext(iterator)
    for _ in range(1001):
        core.bus.publish(JobProgress(conv, job.id, MessageChunk("acp1", "stale")))
    assert "event: resync" in await anext(iterator)
    core.bus.publish(JobProgress(conv, job.id, MessageChunk("acp1", "fresh")))
    finished = core.store.finish_job(job.id, JobStatus.COMPLETED, answer="fresh")
    core.bus.publish(JobFinished(conv, finished))
    frame = await anext(iterator)
    assert "fresh" in frame and "stale" not in frame
    assert "event: JobFinished" in await anext(iterator)
    with pytest.raises(StopAsyncIteration):
        await anext(iterator)
    assert core.bus.subscriber_count == 0


async def test_websocket_scope_cannot_bypass_owner_checks():
    from acp_gateway.api.security import OwnerAccess

    reached = []

    async def inner(scope, receive, send):
        reached.append(scope["type"])

    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "websocket.connect"}

    app = OwnerAccess(inner, token=OWNER, max_body_bytes=1024)
    await app({"type": "websocket", "path": "/ws", "headers": []}, receive, send)
    assert not reached
    assert sent == [{"type": "websocket.close", "code": 1008}]


async def test_job_history_is_cli_thread_scoped_and_bounded(api):
    client, core, _ = api
    for channel, key in [("cli", "default"), ("cli", "other"), ("telegram", "default")]:
        record = core.store.add_session(
            Conversation(channel, key, "removed"), f"{channel}-{key}", "/work"
        )
        for i in range(3):
            job = core.store.add_job(f"{channel}-{key}-{i}", record.id)
            core.store.finish_job(job.id, JobStatus.COMPLETED, answer="PRIVATE HEAVY ANSWER")
    response = await client.get("/jobs", params={"limit": 2})
    assert response.status_code == 200
    result = response.json()
    assert len(result["jobs"]) == 2 and result["next_before"]
    assert "PRIVATE" not in response.text and "answer" not in response.text
    assert all(j["conversation"]["key"] == "default" for j in result["jobs"])
    more = await client.get("/jobs", params={"before": result["next_before"], "limit": 2})
    assert len(more.json()["jobs"]) == 1
    assert (await client.get("/jobs", params={"before": "cli-other-0"})).status_code == 404
    assert (await client.get("/jobs", params={"limit": 51})).status_code == 422
    assert (await client.get("/jobs", params={"active": True})).json()["jobs"] == []
    assert (await client.get("/jobs", headers={"Authorization": "Bearer wrong"})).status_code == 401


async def test_replacement_serves_only_authenticated_checks_until_host_activation(
    tmp_path, monkeypatch
):
    import asyncio

    from acp_gateway import update_bootstrap

    cfg = config(tmp_path, {"ACPGW_API_TOKEN": OWNER, "ACPGW_MCP_TOKEN": "another-secret"})
    hold = tmp_path / "update-spool" / "docker-startup.hold"
    hold.parent.mkdir(mode=0o700)
    hold.write_text("a" * 32)
    hold.chmod(0o600)
    monkeypatch.setattr("acp_gateway.updates.in_container", lambda: True)
    monkeypatch.setattr(
        update_bootstrap,
        "ensure_updates",
        lambda *a, **kw: update_bootstrap.BootstrapResult(True, "ready"),
    )
    started = []
    with configured_app(cfg) as app:
        core = app.state.core
        actual_start = core.start

        async def start():
            started.append(1)
            await actual_start()

        monkeypatch.setattr(core, "start", start)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://127.0.0.1",
                headers={"Authorization": f"Bearer {OWNER}"},
            ) as client,
        ):
            assert not started
            assert (
                await client.get("/health", headers={"Authorization": "wrong"})
            ).status_code == 401
            assert (await client.get("/health")).status_code == 200
            state = (await client.get("/maintenance")).json()
            assert state["reserved"] and state["docker_hold"] == "a" * 32
            assert (
                await client.post("/maintenance/resume", json={"force": True})
            ).status_code == 503
            assert (await client.get("/jobs")).status_code == 503
            assert (await client.post("/mcp")).status_code == 503
            assert not started
            hold.unlink()
            async with asyncio.timeout(3):
                while (await client.get("/maintenance")).json()["reserved"]:
                    await asyncio.sleep(0.03)
            assert started == [1]
            assert (await client.get("/jobs")).status_code == 200


def test_docker_startup_refuses_invalid_handoff_before_migration(tmp_path, monkeypatch):
    cfg = config(tmp_path, {"ACPGW_API_TOKEN": OWNER})
    hold = tmp_path / "update-spool" / "docker-startup.hold"
    hold.parent.mkdir(mode=0o700)
    hold.write_text("wrong")
    monkeypatch.setattr("acp_gateway.updates.in_container", lambda: True)
    with pytest.raises(ValueError, match="startup hold"), configured_app(cfg):
        pytest.fail("invalid update hold must fail closed")
    assert not (tmp_path / "gateway.db").exists()


@pytest.mark.parametrize("event", ["stop", "changed", "activation_failed"])
async def test_replacement_never_auto_opens_on_an_interrupted_activation(
    tmp_path, monkeypatch, event
):
    import asyncio

    cfg = config(tmp_path, {"ACPGW_API_TOKEN": OWNER})
    hold = tmp_path / "update-spool" / "docker-startup.hold"
    hold.parent.mkdir(mode=0o700)
    hold.write_text("a" * 32)
    hold.chmod(0o600)
    monkeypatch.setattr("acp_gateway.updates.in_container", lambda: True)
    events = []
    with configured_app(cfg) as app:
        core = app.state.core
        original_close = core.close

        async def close():
            events.append("close")
            await original_close()

        async def start():
            events.append("start")
            raise ValueError("local activation unavailable")

        monkeypatch.setattr(core, "start", start)
        monkeypatch.setattr(core, "close", close)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://127.0.0.1",
                headers={"Authorization": f"Bearer {OWNER}"},
            ) as client,
        ):
            if event == "activation_failed":
                hold.unlink()
            if event == "changed":
                hold.write_text("b" * 32)
            if event != "stop":
                async with asyncio.timeout(3):
                    while (await client.get("/health")).status_code != 503:
                        await asyncio.sleep(0.03)
            assert (await client.get("/jobs")).status_code == 503
            socket_responses = []

            async def send(message):
                socket_responses.append(message)

            await app({"type": "websocket", "path": "/mcp"}, None, send)
            assert socket_responses == [{"type": "websocket.close", "code": 1008}]
    assert events == (["start", "close"] if event == "activation_failed" else ["close"])
