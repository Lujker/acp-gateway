"""Owner API. Agent/MCP credentials are never accepted as owner credentials."""

from __future__ import annotations

import asyncio
import contextlib
import json
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import SecretStr

from acp_gateway import __version__
from acp_gateway.agents import AgentError, AuthenticationFailed, SessionBusy
from acp_gateway.agents.errors import ModelRefused
from acp_gateway.channels.cli import CliChannel
from acp_gateway.connectors.diagnostics import computer_diagnostics as connector_diagnostics
from acp_gateway.core import (
    ApprovalNotFound,
    GatewayCore,
    GatewayError,
    JobFinished,
    JobNotFound,
    JobProgress,
    MaintenanceBlocked,
    PolicyDenied,
    RateLimited,
    SelectionChanged,
    UnknownAgent,
    UnknownSession,
    for_approver,
)
from acp_gateway.core.bus import Subscription
from acp_gateway.log import get_logger, redact_value
from acp_gateway.storage import Conversation, JobStatus

from .clients import install_clients
from .schemas import (
    ApprovalDecision,
    ConversationRequest,
    MaintenanceResume,
    ModelDefaultRequest,
    ModelReconcileRequest,
    ModelSelectionRequest,
    NewSessionRequest,
    PromptRequest,
)
from .security import OwnerAccess, body_limit

Wait = Annotated[float, Query(ge=0, le=300, allow_inf_nan=False)]


def _sse(kind: str, data) -> str:
    # Escape Unicode line separators too: common SSE readers split them as lines.
    encoded = json.dumps(
        redact_value(jsonable_encoder(data)), ensure_ascii=True, separators=(",", ":")
    )
    return f"event: {kind}\ndata: {encoded}\n\n"


def create_app(
    core: GatewayCore,
    cli: CliChannel,
    token: SecretStr,
    *,
    mcp=None,
    ingress=None,
    startup=None,
    startup_hold=None,
    pairing=None,
    allowed_telegram=(),
    web=None,
) -> FastAPI:
    if not token.get_secret_value():
        raise ValueError("the owner API token is required")
    run = core.dispatcher_run

    @asynccontextmanager
    async def lifespan(app):
        background = None
        try:
            async with AsyncExitStack() as stack:
                if mcp is not None:
                    await stack.enter_async_context(mcp.server.session_manager.run())
                await core.start()
                if ingress is not None:
                    await stack.enter_async_context(ingress())
                if app.state.web_app is not None:
                    from .web import listen_web

                    await stack.enter_async_context(listen_web(app.state.web_app, web.port))
                if startup is not None:
                    # Never delay health or owner control on provisioning: the
                    # selected updater may still be finishing an application update.
                    background = asyncio.create_task(startup())
                if run:
                    stack.callback(run.stop)
                    run.ready()
                yield
        finally:
            app.state.client_devices.close()
            if background is not None:
                background.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await background
            await core.close()

    lifecycle = startup_hold.lifespan(lifespan, core) if startup_hold else lifespan
    app = FastAPI(lifespan=lifecycle, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.core = core
    app.state.dispatcher_run = run
    app.state.cli = cli
    client_app = install_clients(app, core, pairing, allowed_telegram)
    app.state.web_app = None
    if web is not None and web.enabled:
        from .web import install_web

        app.state.web_app = install_web(app, client_app, web.origin)
    app.add_middleware(
        OwnerAccess,
        token=token.get_secret_value(),
        max_body_bytes=body_limit(core.policy.settings.max_prompt_length),
        mcp_app=mcp.app if mcp is not None else None,
        client_app=client_app,
        dispatcher_run=run,
        startup_hold=startup_hold,
    )

    @app.exception_handler(AgentError)
    @app.exception_handler(GatewayError)
    async def known_error(request, exc):
        if isinstance(exc, RateLimited):
            return JSONResponse(
                {"detail": str(exc)},
                status_code=429,
                headers={"Retry-After": str(exc.retry_after)},
            )
        if isinstance(exc, (UnknownAgent, UnknownSession, JobNotFound, ApprovalNotFound)):
            status = 404
        elif isinstance(exc, (SessionBusy, ModelRefused, MaintenanceBlocked, SelectionChanged)):
            status = 409
        elif isinstance(exc, (PolicyDenied, AuthenticationFailed)):
            status = 403
        elif isinstance(exc, AgentError):
            status = 503
        else:
            status = 400
        return JSONResponse({"detail": str(exc)}, status_code=status)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        get_logger(__name__).error("owner API failed", exc_info=exc)
        return JSONResponse(
            {"detail": "internal gateway error"},
            status_code=500,
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Don't echo prompts, credentials or non-finite JSON values in errors.
        errors = [{k: e[k] for k in ("loc", "msg", "type")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    def conversation(agent: str | None, thread: str) -> Conversation:
        if agent is None:
            if len(core.agents) != 1:
                raise HTTPException(400, "select an agent with --agent or the agent field")
            agent = next(iter(core.agents))
        agent = core.resolve_agent(agent)
        core.agent(agent)
        try:
            return Conversation("cli", thread, agent)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def owned_session(session_id: int, agent: str | None, thread: str):
        conv = conversation(agent, thread)
        session = core.store.session(session_id)
        if session is None or session.conversation != conv:
            raise UnknownSession("this conversation does not own that session")
        return conv, session

    def computer_diagnostics():
        dispatcher = getattr(app.state, "dispatcher", None)
        if dispatcher is None:
            raise HTTPException(503, "computer ingress is disabled")
        return connector_diagnostics(core, dispatcher)

    def activity():
        result = core.maintenance_status()
        if startup_hold and not startup_hold.ready:
            result["reserved"] = True
            if not startup_hold.released and not startup_hold.failed:
                result["docker_hold"] = startup_hold.operation
        return result

    @app.get("/maintenance")
    async def maintenance_status():
        return activity()

    @app.post("/maintenance/prepare")
    async def maintenance_prepare():
        token = core.prepare_maintenance()
        return {"token": token, "maintenance": core.maintenance_status()}

    @app.post("/maintenance/resume")
    async def maintenance_resume(body: MaintenanceResume):
        core.resume_maintenance(body.token, force=body.force)
        return core.maintenance_status()

    @app.get("/computers")
    async def computers():
        return computer_diagnostics()

    @app.get("/health")
    async def health():
        dispatcher = getattr(app.state, "dispatcher", None)
        computers = dispatcher.status() if dispatcher is not None else []
        return {
            "maintenance": activity(),
            "gateway": {
                "version": __version__,
                "status": ("checking" if startup_hold and not startup_hold.ready else "running"),
                **({"standby": {"role": run.role, "phase": run.phase}} if run else {}),
            },
            "database": {"schema_version": core.store.schema_version},
            "agents": [
                {
                    "alias": a,
                    "title": c.profile.display_name,
                    "connected": c.connected,
                    "info": c.agent_info,
                }
                for a, c in core.agents.items()
            ],
            "channels": [
                {"name": c.name, "connected": c.connected, "can_approve": c.can_approve}
                for c in core.channels.values()
            ],
            "running_jobs": len(core.running_jobs()),
            "computers": computers,
        }

    async def agent_health(alias: str, check: bool = False):
        alias = core.resolve_agent(alias)
        client = core.agent(alias)
        error = None
        if check:
            try:
                # An ACP initialize only: no sessions/prompts/agent actions.
                await asyncio.wait_for(client.connect(), 10)
            except TimeoutError:
                error = "agent health probe timed out"
            except AgentError as exc:
                error = str(exc)
        data = {
            "alias": alias,
            "connected": client.connected,
            "status": "connected" if client.connected else "disconnected",
            "info": client.agent_info,
            "error": error,
        }
        return JSONResponse(redact_value(data), status_code=200 if client.connected else 503)

    async def channel_health(name: str):
        channel = core.channels.get(name)
        if channel is None:
            raise HTTPException(404, "unknown channel")
        return JSONResponse(
            {
                "name": name,
                "connected": channel.connected,
                "can_approve": channel.can_approve,
                "status": "connected" if channel.connected else "unavailable",
            },
            status_code=200 if channel.connected else 503,
        )

    app.get("/health/agents/{alias:path}")(agent_health)
    app.get("/health/channels/{name}")(channel_health)

    @app.get("/health/{target:path}")
    async def component_health(target: str, check: bool = False):
        if "/" in target:
            target = core.resolve_agent(target)
        if target in core.agents and target in core.channels:
            raise HTTPException(400, "use /health/agents/ or /health/channels/ for this name")
        if target in core.agents:
            return await agent_health(target, check)
        return await channel_health(target)

    @app.get("/sessions")
    async def sessions(agent: str | None = None, thread: str = "default"):
        conv = conversation(agent, thread)
        active = core.active_session(conv)
        return {
            "sessions": jsonable_encoder(core.sessions(conv)),
            "active_session_id": active.id if active else None,
            "active_revision": core.store.active_revision(conv),
        }

    @app.post("/sessions", status_code=201)
    async def new_session(body: NewSessionRequest):
        return jsonable_encoder(
            await core.new_session(conversation(body.agent, body.thread), body.cwd)
        )

    @app.post("/sessions/{session_id}/activate")
    async def activate(session_id: int, body: ConversationRequest):
        conv, session = owned_session(session_id, body.agent, body.thread)
        return jsonable_encoder(core.switch_session(conv, session.acp_session_id))

    @app.get("/model-default")
    async def model_default(agent: str | None = None, thread: str = "default"):
        return core.model_default(conversation(agent, thread))

    @app.put("/model-default")
    async def model_default_set(body: ModelDefaultRequest):
        return core.set_model_default(
            conversation(body.agent, body.thread), provider=body.provider, model=body.model
        )

    @app.delete("/model-default")
    async def model_default_clear(agent: str | None = None, thread: str = "default"):
        return core.clear_model_default(conversation(agent, thread))

    @app.get("/sessions/{session_id}/model-state")
    async def session_model_state(
        session_id: int, agent: str | None = None, thread: str = "default"
    ):
        conv, _ = owned_session(session_id, agent, thread)
        return core.model_state(conv, session_id)

    @app.get("/sessions/{session_id}/models")
    async def session_models(
        session_id: int,
        agent: str | None = None,
        thread: str = "default",
        expected_revision: Annotated[int | None, Query(ge=0)] = None,
    ):
        conv, _ = owned_session(session_id, agent, thread)
        return await core.model_options(
            conv, dialogue_id=session_id, expected_revision=expected_revision
        )

    @app.post("/sessions/{session_id}/model-reconcile")
    async def session_model_reconcile(session_id: int, body: ModelReconcileRequest):
        conv, _ = owned_session(session_id, body.agent, body.thread)
        return await core.reconcile_model(
            conv, dialogue_id=session_id, expected_revision=body.expected_revision
        )

    @app.post("/sessions/{session_id}/model")
    async def session_model_set(session_id: int, body: ModelSelectionRequest):
        conv, _ = owned_session(session_id, body.agent, body.thread)
        return await core.set_model(
            conv,
            dialogue_id=session_id,
            expected_revision=body.expected_revision,
            provider=body.provider,
            model=body.model,
            confirmation_token=body.confirmation_token,
        )

    async def prompt(body: PromptRequest, session_id: int | None = None):
        conv = conversation(body.agent, body.thread)
        acp_session_id = None
        if session_id is not None:
            conv, session = owned_session(session_id, body.agent, body.thread)
            acp_session_id = session.acp_session_id
        job = await core.submit(conv, body.text, acp_session_id=acp_session_id)
        return jsonable_encoder(await core.wait(job.id, body.wait))

    @app.post("/messages", status_code=202)
    async def messages(body: PromptRequest):
        return await prompt(body)

    @app.post("/sessions/{session_id}/messages", status_code=202)
    async def session_messages(session_id: int, body: PromptRequest):
        return await prompt(body, session_id)

    @app.get("/jobs")
    async def jobs(
        thread: str = "default",
        agent: str | None = None,
        before: str | None = None,
        active: bool = False,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
    ):
        try:
            return jsonable_encoder(
                core.job_history(
                    "cli",
                    thread,
                    before=before,
                    limit=limit,
                    active=active,
                    agent=agent,
                )
            )
        except ValueError:
            raise HTTPException(422, "invalid history scope") from None

    @app.get("/jobs/{job_id}")
    async def job(job_id: str, wait: Wait = 0):
        record = await core.wait(job_id, wait)
        data = jsonable_encoder(record)
        if record.status.value == "interrupted" and (saved := core.store.recovery.saved(job_id)):
            data.update(answer=saved, recovered=True)
        return data

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str):
        return jsonable_encoder(await core.cancel_job(job_id))

    @app.post("/stop")
    async def stop(body: ConversationRequest):
        return jsonable_encoder(await core.cancel(conversation(body.agent, body.thread)))

    async def stream(events: Subscription, *, snapshot=None, job_id=None):
        try:
            if snapshot is not None:
                yield _sse("snapshot", snapshot)
                if snapshot.status is not JobStatus.RUNNING:
                    return
            dropped = 0
            while True:
                if events.dropped != dropped:
                    dropped = events.dropped
                    # These chunks precede the snapshot and must not be replayed after it.
                    events.discard_pending()
                    current = core.job(job_id) if job_id else {"dropped": dropped}
                    yield _sse("resync", current)
                    if job_id and current.status.finished:
                        return
                try:
                    event = await asyncio.wait_for(events.get(), 10)
                except TimeoutError:
                    if job_id:
                        current = core.job(job_id)
                        yield _sse("resync", current)
                        if current.status.finished:
                            return
                    else:
                        yield ": keepalive\n\n"
                    continue
                if event is None:
                    return
                data = jsonable_encoder(event)
                if isinstance(event, JobProgress):
                    data["event_type"] = type(event.event).__name__
                yield _sse(type(event).__name__, data)
                if isinstance(event, JobFinished) and job_id:
                    return
        finally:
            events.close()

    def sse_response(iterator):
        return StreamingResponse(
            iterator, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get("/jobs/{job_id}/events")
    async def job_events(job_id: str):
        core.job(job_id)

        async def watch_job():
            with core.bus.subscribe(
                lambda e: (
                    isinstance(e, JobProgress | JobFinished)
                    and (e.job_id if isinstance(e, JobProgress) else e.job.id) == job_id
                )
            ) as events:
                snapshot = core.job(job_id)
                async for frame in stream(events, snapshot=snapshot, job_id=job_id):
                    yield frame

        return sse_response(watch_job())

    @app.get("/events")
    async def all_events():
        async def watch_all():
            with core.bus.subscribe() as events:
                async for frame in stream(events):
                    yield frame

        return sse_response(watch_all())

    @app.get("/approvals")
    async def approvals():
        pending = core.pending_approvals("cli") if core.policy.can_approve(cli) else []
        return {"approvals": redact_value(jsonable_encoder(pending))}

    @app.get("/approvals/events")
    async def approval_events():
        async def watch():
            lease = cli.attach("local-api-owner")
            try:
                events = core.bus.subscribe(for_approver("cli"))
                with events:
                    pending = core.pending_approvals("cli") if core.policy.can_approve(cli) else []
                    yield _sse("connected", {"lease_id": lease, "approvals": pending})
                    async for frame in stream(events):
                        yield frame
            finally:
                cli.detach(lease)

        return sse_response(watch())

    @app.post("/approvals/{approval_id}")
    async def decide(approval_id: str, body: ApprovalDecision):
        actor = cli.actor(body.lease_id)
        core.resolve_approval(approval_id, body.option_id, channel="cli", actor=actor)
        return {"status": "settled"}

    return app
