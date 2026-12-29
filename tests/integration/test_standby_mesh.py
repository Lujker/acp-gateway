"""A real process exit between a direct request and a two-relay WSS receipt."""

import asyncio
import json
import os
import socket
import sys
import threading
from contextlib import AsyncExitStack, closing
from pathlib import Path
from types import SimpleNamespace

import httpx

from acp_gateway import standby, update_bootstrap
from acp_gateway.connectors.control import run_connector
from acp_gateway.connectors.protocol import Hello
from acp_gateway.connectors.receipts import ReceiptJournal
from acp_gateway.daemon import configured_app
from acp_gateway.storage import Conversation
from fakes.certs import fingerprint, make_cert
from fakes.mesh import Identities, relay_ports
from integration.test_client_api import grant
from integration.test_connector_resume import LocalAgent, eventually
from integration.test_local_takeover import _child
from integration.test_mesh_control import hello

PATH = ("pc", "entry", "exit")
COMMAND = {
    "jsonrpc": "2.0",
    "id": 13,
    "method": "session/prompt",
    "params": {"sessionId": "native", "prompt": [{"type": "text", "text": "exactly once"}]},
}


async def send_one_turn(app, port):
    """Run in the existing disposable primary fixture, with no updater or real agent."""
    store = app.state.core.store
    for name in PATH[1:]:
        store.computers.issue(name, Path.cwd() / f"{name}.key", display_name=name)
    _, old = app.state.client_devices.issue(
        name="old", channels=["cli"], permissions=["results"], computer="pc", ttl_minutes=1
    )
    print("READY " + json.dumps([port, [old]]), flush=True)
    if (await asyncio.to_thread(sys.stdin.readline)).strip() != "send":
        return
    dispatcher = app.state.dispatcher
    await eventually(lambda: "pc" in dispatcher.active, 12)
    stream = await dispatcher.open_agent("pc", "echo")
    session = store.add_session(Conversation("cli", "owner", "pc/echo"), "native", "/work")
    store.add_job("c0ffee", session.id, prompt="exactly once")
    stream.observe_turn("native", lambda *a: None, "c0ffee")
    await stream.send(COMMAND)
    if (await asyncio.to_thread(sys.stdin.readline)).strip() == "crash":
        os._exit(25)


async def _stop(task):
    task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    if isinstance(outcome, Exception):
        raise outcome


async def test_crash_and_changed_network_deliver_one_result_to_new_authorized_reader(
    tmp_path, monkeypatch
):
    cert, key = make_cert(tmp_path, ca=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"wss://127.0.0.1:{port}/connect"
    listener = {
        "enabled": True,
        "tls_cert": cert,
        "tls_key": key,
        "port": port,
        "result_recovery": True,
    }
    agent, opens = LocalAgent(), []
    local = tmp_path / "local" / "turns.db"
    armed = threading.Event()
    wait = standby._wait_for_exit

    def track(exited):
        armed.set()
        wait(exited)

    monkeypatch.setattr(standby, "_wait_for_exit", track)
    monkeypatch.setattr(
        update_bootstrap, "ensure_updates", lambda *a, **k: SimpleNamespace(ready=True)
    )

    async def open_agent(alias):
        opens.append(alias)
        return agent

    def start(node, mesh=None, journal=None):
        relay = node != "pc"
        return asyncio.create_task(
            run_connector(
                url,
                credential=(tmp_path / f"{node}.key").read_text().strip(),
                fingerprint=fingerprint(cert),
                mesh=mesh,
                receipt_journal=journal,
                local_factory=None if relay else open_agent,
                hello=Hello(version=2, computer_id=node, agents=[], role="relay")
                if relay
                else hello(node),
            )
        )

    with _child(tmp_path, listener) as (child, cfg, old), closing(ReceiptJournal(local)) as journal:
        observer = asyncio.create_task(asyncio.to_thread(standby.wait_for_owner, cfg))
        try:
            assert await asyncio.to_thread(armed.wait, 15)
            worker = start("pc", journal=journal)
            try:
                child.stdin.write("send\n")
                child.stdin.flush()
                await eventually(lambda: agent.received == [COMMAND], 12)
                child.stdin.write("crash\n")
                child.stdin.flush()
                assert await asyncio.to_thread(child.wait, 15) == 25
                agent.outgoing.put_nowait(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": "native",
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "after crash"},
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
                    ).fetchone(),
                    10,
                )
                ticket = await asyncio.wait_for(observer, 15)
                assert ticket is not None
            finally:
                await _stop(worker)
        finally:
            if not observer.done():
                observer.cancel()
                await asyncio.gather(observer, return_exceptions=True)
    machines = Identities(tmp_path / "tls", [PATH])
    with (
        configured_app(cfg, takeover=ticket) as recovered,
        closing(ReceiptJournal(local)) as journal,
    ):
        async with (
            recovered.router.lifespan_context(recovered),
            relay_ports("entry", "exit") as ports,
            AsyncExitStack() as tasks,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(recovered),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer test-standby-owner"},
            ) as api,
        ):
            dispatcher = recovered.state.dispatcher
            for node in reversed(PATH[1:]):
                mesh = machines.network(node, [PATH], ports, url)
                mesh.settings = mesh.settings.model_copy(update={"relay_only": True})
                task = start(node, mesh)
                tasks.push_async_callback(_stop, task)
                await eventually(
                    lambda mesh=mesh, node=node: mesh._admitting and node in dispatcher.active, 15
                )
            loop = asyncio.get_running_loop()
            dial = loop.create_connection

            async def block_direct(factory, host=None, port=None, **kwargs):
                if kwargs.get("ssl") and kwargs.get("sock") is None and port == listener["port"]:
                    raise ConnectionRefusedError("simulated direct outage")
                return await dial(factory, host, port, **kwargs)

            monkeypatch.setattr(loop, "create_connection", block_direct)
            worker = start("pc", machines.network("pc", [PATH], ports, url), journal)
            tasks.push_async_callback(_stop, worker)
            await eventually(
                lambda: journal.conn.execute(
                    "SELECT 1 FROM receipts WHERE state='acked'"
                ).fetchone(),
                15,
            )
            row = next(r for r in dispatcher.status() if r["computer_id"] == "pc")
            assert row["route"]["via"] == ["entry", "exit"]
            assert (await api.get("/health")).json()["gateway"]["standby"]["role"] == "promoted"
            task_url = "/api/v1/tasks/c0ffee"
            assert (
                await api.get(task_url, headers={"Authorization": "Bearer " + old[0]})
            ).status_code == 401
            _, reader = await grant(api, computer="pc", permissions=["results"])
            _, limited = await grant(api, computer="pc")
            _, other = await grant(api, computer="entry", permissions=["results"])
            assert (await api.get(task_url + "/result", headers=limited)).status_code == 403
            assert (await api.get(task_url + "/result", headers=other)).status_code == 404
            answer = (await api.get(task_url + "/result", headers=reader)).json()
            assert answer["answer"] == "after crash" and answer["status"] == "interrupted"
            history = (await api.get(task_url + "/timeline", headers=reader)).json()
            events = [e["kind"] for e in history["events"]]
            assert events.count("result_recovered") == 1 and "turn_interrupted" in events
            assert opens == ["echo"] and agent.received == [COMMAND]
