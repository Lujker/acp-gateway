"""Local WSS with synthetic ACP only. Never run a real tool, bot or agent."""

import asyncio
import ssl
from contextlib import closing
from uuid import uuid4

import pytest

from acp_gateway.connectors.control import (
    ConnectorAccessError,
    ControlDispatcher,
    connect_control,
    run_connector,
)
from acp_gateway.connectors.receipts import ReceiptJournal
from acp_gateway.storage import Conversation, JobStatus, Store
from acp_gateway.storage.task_feed import TaskScope
from fakes.certs import fingerprint, make_cert
from integration.test_connector_resume import LocalAgent, eventually
from integration.test_mesh_control import hello


@pytest.mark.parametrize("cut", ["after_answer", "after_ack"])
async def test_two_restarts_never_replay_or_lose_the_only_confirmed_copy(tmp_path, cut):
    cert, key = make_cert(tmp_path, ca=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    path, token = tmp_path / "main.db", tmp_path / "computer.key"
    local = tmp_path / "cache" / "turns.db"
    agent = LocalAgent()
    opens, events = [], []
    cmd = {
        "jsonrpc": "2.0",
        "method": "session/prompt",
        "id": 13,
        "params": {
            "sessionId": "native",
            "prompt": [{"type": "text", "text": "one request"}],
        },
    }
    scope = TaskScope(frozenset({"cli"}), frozenset(), "work")

    async def factory(alias):
        opens.append(alias)
        return agent

    def connector(journal):
        return asyncio.create_task(
            run_connector(
                url,
                credential=token.read_text().strip(),
                hello=hello("work"),
                local_factory=factory,
                fingerprint=fingerprint(cert),
                receipt_journal=journal,
            )
        )

    async def stop(task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    with closing(Store.open(path)) as store, closing(ReceiptJournal(local)) as journal:
        store.computers.issue("work", token, display_name="Work")
        dispatcher = ControlDispatcher(store.computers, result_store=store.recovery)
        async with dispatcher.listen("127.0.0.1", 0, tls=ctx) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"wss://127.0.0.1:{port}/connect"
            task = connector(journal)
            try:
                await eventually(lambda: "work" in dispatcher.active, 10)
                stream = await dispatcher.open_agent("work", "echo")
                session = store.add_session(
                    Conversation("cli", "owner", "work/echo"), "native", "/work"
                )
                store.add_job("job", session.id, delivery_namespace="bot")
                stream.observe_turn("native", lambda *args: None, "job")
                await stream.send(cmd)
                await eventually(lambda: agent.received == [cmd])
                # The response is locally complete but never returns to the first process.
                dispatcher.active["work"].connection.transport.abort()
                await eventually(lambda: dispatcher.status()[0]["parked_streams"] == 1)
                agent.outgoing.put_nowait(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": "native",
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "finished"},
                            },
                        },
                    }
                )
                agent.outgoing.put_nowait(
                    {"jsonrpc": "2.0", "id": 13, "result": {"stopReason": "end_turn"}}
                )
                await eventually(
                    lambda: journal.conn.execute(
                        "SELECT 1 FROM receipts WHERE state='ready'"
                    ).fetchone()
                )
            finally:
                await stop(task)
                dispatcher._drop_parked("work")

    with closing(Store.open(path)) as store, closing(ReceiptJournal(local)) as journal:
        assert store.interrupt_running_jobs() == 1
        assert store.deliveries.claim("bot", "job")
        store.deliveries.recover("bot")
        dispatcher = ControlDispatcher(store.computers, result_store=store.recovery)
        dispatcher.on_recovered = events.append
        original = store.recovery.acknowledged
        if cut == "after_ack":
            # The ACK arrives at the PC, but the dispatcher loses its confirmation.
            def lost(*args):
                store.recovery.acknowledged = original
                store.recovery.defer(args[-1], -1)
                raise OSError("lost ACK")

            store.recovery.acknowledged = lost
        async with dispatcher.listen("127.0.0.1", port, tls=ctx):
            task = connector(journal)
            try:
                await eventually(lambda: events == ["job"], 10)
                await eventually(
                    lambda: (
                        not store.recovery.due("work", 1)
                        and store._conn.execute(
                            "SELECT acked FROM job_recovery WHERE job_id='job'"
                        ).fetchone()[0]
                    ),
                    12,
                )
                assert journal.conn.execute("SELECT state FROM receipts").fetchone()[0] == "acked"
                assert store.task_feed.result(scope, "job")["answer"] == "finished"
                assert (
                    store.task_feed.timeline(scope, "job")["events"][-1]["kind"]
                    == "result_recovered"
                )
                assert store.job("job").status == JobStatus.INTERRUPTED
                assert not store.deliveries.due("bot")
                assert store.deliveries.get("bot", "job")["state"] == "unknown"
                assert events == ["job"] and opens == ["echo"] and agent.received == [cmd]
            finally:
                await stop(task)


@pytest.mark.parametrize(
    ("dispatcher_enabled", "connector_enabled"), [(False, True), (True, False)]
)
async def test_legacy_registration_omits_result_extension(
    tmp_path, dispatcher_enabled, connector_enabled
):
    cert, key = make_cert(tmp_path, ca=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    with closing(Store.open(":memory:")) as store:
        token = tmp_path / "key"
        store.computers.issue("work", token, display_name="Work")
        dispatcher = ControlDispatcher(
            store.computers, result_store=store.recovery if dispatcher_enabled else None
        )
        async with dispatcher.listen("127.0.0.1", 0, tls=ctx) as server:
            url = f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}/connect"
            connection, welcome = await connect_control(
                url,
                credential=token.read_text().strip(),
                hello=hello("work"),
                stream_resume=True,
                fingerprint=fingerprint(cert),
                result_recovery=connector_enabled,
            )
            try:
                assert welcome.stream_resume == 1 and welcome.result_recovery is None
                assert "result_recovery" not in welcome.model_dump(exclude_none=True)
            finally:
                await connection.close()


async def test_recovery_rejects_plaintext_before_connect():
    with pytest.raises(ConnectorAccessError, match="WSS"):
        await connect_control(
            "ws://127.0.0.1:8766/connect",
            credential=uuid4().hex,
            hello=hello("work"),
            stream_resume=True,
            result_recovery=True,
        )


async def test_connector_only_restart_recovers_ready_text_with_live_gateway(tmp_path, monkeypatch):
    from pydantic import SecretStr

    from acp_gateway.agents import AgentClient
    from acp_gateway.config import AgentProfile
    from acp_gateway.connectors.policy import LocalAgentPolicy, PolicyTransport
    from acp_gateway.connectors.relay import _LocalStream
    from acp_gateway.core import GatewayCore
    from fakes.fake_goose import FakeGooseServer
    from integration.test_connector_resume import SECRET

    cache = tmp_path / "pc" / "turns.db"
    cert, key = make_cert(tmp_path, ca=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    with closing(Store.open(tmp_path / "live.db")) as store, FakeGooseServer(SECRET) as goose:
        token = tmp_path / "computer.key"
        store.computers.issue("work", token, display_name="Work")
        dispatcher = ControlDispatcher(store.computers, result_store=store.recovery)
        profile = AgentProfile(alias="echo", kind="goose", url=goose.url("ws"), default_cwd="/work")
        direct = AgentClient(profile, SecretStr(SECRET), pin_dir=tmp_path / "local")

        async def factory(alias):
            transport, _ = await direct.open_transport()
            return PolicyTransport(transport, LocalAgentPolicy.from_profile(profile))

        client = AgentClient(
            profile.model_copy(update={"backend": "connector", "computer_id": "work", "url": None}),
            pin_dir=tmp_path / "remote",
            transport_factory=lambda: dispatcher.open_agent("work", "echo"),
            reconnect_delays=(),
            request_timeout=8,
        )
        core = GatewayCore(store, {"work/echo": client})
        await core.start()
        persisted = asyncio.Event()
        deliver = _LocalStream.deliver

        async def interrupt(self, message):
            if "stopReason" in message.get("result", {}):
                persisted.set()
                await asyncio.Future()
            await deliver(self, message)

        monkeypatch.setattr(_LocalStream, "deliver", interrupt)
        async with dispatcher.listen("127.0.0.1", 0, tls=ctx) as server:
            url = f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}/connect"

            def start(pc):
                return asyncio.create_task(
                    run_connector(
                        url,
                        credential=token.read_text().strip(),
                        hello=hello("work"),
                        local_factory=factory,
                        fingerprint=fingerprint(cert),
                        receipt_journal=pc,
                    )
                )

            try:
                with closing(ReceiptJournal(cache)) as pc:
                    task = start(pc)
                    try:
                        await eventually(lambda: "work" in dispatcher.active, 10)
                        job = await core.submit(Conversation("cli", "owner", "work/echo"), "pong")
                        await asyncio.wait_for(persisted.wait(), 5)
                        assert (
                            pc.conn.execute("SELECT state FROM receipts").fetchone()[0] == "ready"
                        )
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                with closing(ReceiptJournal(cache)) as pc:
                    task = start(pc)
                    try:
                        result = await core.wait(job.id, 10)
                        assert result.status == JobStatus.INTERRUPTED
                        await eventually(lambda: store.recovery.saved(job.id) == "pong", 12)
                        assert (
                            goose.sessions[job.acp_session_id].history.count(("user", "pong")) == 1
                        )
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            finally:
                await core.close()
                await direct.close()
