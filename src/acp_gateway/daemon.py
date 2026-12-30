"""Compose the configured core and run one owner API per data directory."""

import asyncio
import contextlib
import secrets
import sqlite3
import ssl
from contextlib import ExitStack, asynccontextmanager, contextmanager

import uvicorn
from filelock import FileLock, Timeout

from acp_gateway.agents import AgentClient
from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.channels.mcp import McpChannel
from acp_gateway.config import AppConfig
from acp_gateway.connectors.control import ControlDispatcher
from acp_gateway.core import GatewayCore
from acp_gateway.docker_startup import startup_hold
from acp_gateway.log import configure_logging, get_logger
from acp_gateway.standby import DispatcherRun, Ticket, verify_location
from acp_gateway.standby_storage import GUARD, process_guard
from acp_gateway.storage import Store


async def sweep_pairing(pairing, *, interval=30):
    while True:
        try:
            pairing.cleanup()
        except sqlite3.Error:
            get_logger(__name__).warning("pairing expiry cleanup unavailable")
        await asyncio.sleep(interval)


def owner_token(config: AppConfig):
    token = config.secrets.get(config.settings.gateway.api_token_env)
    if token is None:
        raise ValueError(f"missing owner API token: {config.settings.gateway.api_token_env}")
    mcp = config.secrets.get(config.settings.gateway.mcp_token_env)
    if mcp is not None and secrets.compare_digest(
        token.get_secret_value().encode(), mcp.get_secret_value().encode()
    ):
        raise ValueError("owner API and MCP tokens must be different")
    for profile in config.settings.agents:
        agent_secret = config.secrets.get(profile.secret_env) if profile.secret_env else None
        if agent_secret is not None and secrets.compare_digest(
            token.get_secret_value().encode(), agent_secret.get_secret_value().encode()
        ):
            raise ValueError("owner API and agent credentials must be different")
    return token


@contextmanager
def configured_app(config: AppConfig, *, takeover: Ticket | None = None):
    token = owner_token(config)
    mcp_token = config.secrets.get(config.settings.gateway.mcp_token_env)
    if mcp_token is not None:
        for profile in config.settings.agents:
            secret = config.secrets.get(profile.secret_env) if profile.secret_env else None
            if secret is not None and secrets.compare_digest(
                mcp_token.get_secret_value().encode(), secret.get_secret_value().encode()
            ):
                raise ValueError("MCP and agent credentials must be different")
    missing = config.missing_agent_secrets()
    if missing:
        raise ValueError("missing agent secrets: " + ", ".join(missing))
    data_dir = config.settings.resolved_data_dir()
    standby = config.settings.gateway.local_standby
    with ExitStack() as stack:
        if standby or takeover is not None:
            verify_location(config, takeover)
        else:
            data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if standby or (data_dir / GUARD).exists():
            guard = stack.enter_context(process_guard(data_dir))
        lock = FileLock(data_dir / "daemon.lock", timeout=0, mode=0o600)
        try:
            lock.acquire()
        except Timeout as exc:
            raise ValueError("another gateway daemon already owns this data directory") from exc
        stack.callback(lock.release)
        hold = startup_hold(config)
        if takeover is not None:
            verify_location(config, takeover)
            store = Store.reopen_for_takeover(data_dir)
        else:
            store = Store.open_in(data_dir)
        stack.callback(store.close)
        run = None
        if standby:
            verify_location(config, takeover)
            run = DispatcherRun(config, store, guard, takeover)
            stack.callback(run.stop)
        else:
            store.clear_dispatcher()
        from acp_gateway.pairing import PairingService

        pairing = (
            PairingService(
                store,
                boundary=data_dir / "pairing-boundary.json",
                ttl=config.settings.pairing.request_ttl_seconds,
                capacity=config.settings.pairing.max_requests,
            )
            if config.settings.pairing.enabled and config.settings.connector.enabled
            else None
        )
        dispatcher = (
            ControlDispatcher(
                store.computers,
                connect_path=config.settings.connector.connect_path,
                pairing=pairing,
                result_store=store.recovery if config.settings.connector.result_recovery else None,
                offline_reports=store.offline_reports
                if config.settings.connector.accept_offline_results
                else None,
                offline_agent_reports=store.offline_reports
                if config.settings.connector.accept_offline_agent_results
                else None,
                max_answer_chars=config.settings.policy.max_response_length,
            )
            if config.settings.connector.enabled
            else None
        )
        agents = {
            p.address: AgentClient(
                p,
                config.secrets.get(p.secret_env) if p.secret_env else None,
                pin_dir=data_dir / "pins",
                transport_factory=(lambda p=p: dispatcher.open_agent(p.computer_id, p.alias))
                if p.backend == "connector"
                else None,
            )
            for p in config.settings.agents
        }
        core = GatewayCore(
            store,
            agents,
            dispatcher_run=run,
            policy=config.settings.policy,
            computer_aliases=config.settings.connector.aliases,
            retention=config.settings.retention,
            rate_limits=config.settings.rate_limits,
        )
        if dispatcher is not None:
            from acp_gateway.connectors.catalog import ConnectorCatalog
            from acp_gateway.core.bus import ResultRecovered

            catalog = ConnectorCatalog(core, dispatcher, pin_dir=data_dir / "pins")
            catalog.restore()
            dispatcher.on_registration = catalog.registered
            dispatcher.on_recovered = lambda job_id: core.bus.publish(
                ResultRecovered(core.job(job_id).conversation)
            )
        cli = CliChannel()
        core.add_channel(cli)
        if config.settings.telegram.enabled:
            from acp_gateway.channels.telegram import TelegramChannel
            from acp_gateway.update_journal import Journal
            from acp_gateway.update_service import LocalUpdates, UpdateService
            from acp_gateway.updates import UpdateInventory

            telegram_token = config.secrets.get(config.settings.telegram.token_env)
            if telegram_token is None:
                raise ValueError("missing Telegram bot token")
            for name in config.referenced_secret_names():
                if name == config.settings.telegram.token_env:
                    continue
                other = config.secrets.get(name)
                if other is not None and secrets.compare_digest(
                    telegram_token.get_secret_value().encode(), other.get_secret_value().encode()
                ):
                    raise ValueError("Telegram and other credentials must be different")
            local_updates = LocalUpdates(
                config,
                role="dispatcher",
                target="dispatcher",
                idle_check=lambda: not any(core.maintenance_status().values()),
            )
            inventory = UpdateInventory(
                dispatcher,
                local_report=local_updates.report,
                image_lookup=local_updates.version_allowed,
            )
            update_journal = Journal(data_dir / "update-control.db")
            stack.callback(update_journal.close)
            core.add_channel(
                TelegramChannel(
                    config.settings.telegram,
                    telegram_token,
                    dispatcher=dispatcher,
                    pairing=pairing,
                    update_inventory=inventory,
                    update_service=UpdateService(inventory, update_journal, local_updates),
                )
            )
        mcp = McpChannel(core, mcp_token) if mcp_token is not None else None
        if mcp is not None:
            core.add_channel(mcp)
        ingress = None
        if dispatcher is not None:
            listener = config.settings.connector
            tls = None
            if listener.tls_cert is not None:
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls.minimum_version = ssl.TLSVersion.TLSv1_2
                tls.load_cert_chain(listener.tls_cert, listener.tls_key)

            @asynccontextmanager
            async def ingress():
                async with dispatcher.listen(listener.host, listener.port, tls=tls) as server:
                    sweeper = asyncio.create_task(sweep_pairing(pairing)) if pairing else None
                    try:
                        yield server
                    finally:
                        if sweeper:
                            sweeper.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await sweeper

        async def startup_updates():
            from acp_gateway.update_bootstrap import ensure_updates

            try:
                result = await asyncio.to_thread(ensure_updates, config, role="dispatcher")
                if not result.ready:
                    get_logger(__name__).info("updater not ready", reason=result.reason)
            except Exception:
                get_logger(__name__).exception("updater provisioning failed")

        app = create_app(
            core,
            cli,
            token,
            mcp=mcp,
            ingress=ingress,
            startup=startup_updates,
            startup_hold=hold,
            web=config.settings.web,
            pairing=pairing,
            allowed_telegram=(
                config.settings.telegram.allowed_user_ids
                if config.settings.telegram.enabled
                else ()
            ),
        )
        app.state.dispatcher = dispatcher
        yield app


def serve(config: AppConfig, *, takeover: Ticket | None = None) -> None:
    settings = config.settings
    if takeover is not None:
        verify_location(config, takeover)
    configure_logging(
        settings.logging.level,
        settings.logging.format,
        file=settings.logging.file,
        max_bytes=settings.logging.max_bytes,
        backup_count=settings.logging.backup_count,
    )
    with configured_app(config, takeover=takeover) as app:
        uvicorn.run(
            app,
            host=settings.gateway.host.strip("[]"),
            port=settings.gateway.port,
            workers=1,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=5,
        )
