"""A disposable local primary and two observers. No service or real agent."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn

from acp_gateway.config import AppConfig, SecretStore, Settings
from acp_gateway.daemon import configured_app
from acp_gateway.storage import Conversation, JobStatus


def config(path, port, listener=None):
    return AppConfig(
        Settings(
            data_dir=path, gateway={"port": port, "local_standby": True}, connector=listener or {}
        ),
        SecretStore({"ACPGW_API_TOKEN": "test-standby-owner"}),
        None,
        None,
    )


async def _primary():
    from acp_gateway import update_bootstrap

    update_bootstrap.ensure_updates = lambda *a, **k: SimpleNamespace(ready=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        listener = json.loads(sys.argv[1]) if len(sys.argv) > 1 else None
        with configured_app(config(Path.cwd(), port, listener)) as app:
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
            serving = asyncio.create_task(server.serve(sockets=[sock]))
            async with asyncio.timeout(15):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("standby fixture failed to bind")
                    await asyncio.sleep(0.01)
            core = app.state.core
            store = core.store
            store.computers.issue("pc", Path.cwd() / "pc.key", display_name="PC")
            if listener:
                from integration.test_standby_mesh import send_one_turn

                await send_one_turn(app, port)
                server.should_exit = True
                await serving
                return
            epoch = uuid4()
            store.computers.connection_opened("pc", epoch, ["echo"])
            for job in ("recoverable", "unknown"):
                session = store.add_session(Conversation("cli", job, "pc/echo"), job, "/work")
                store.add_job(job, session.id, delivery_namespace="bot")
                store.recovery.reserve("pc", 1, epoch, uuid4(), "echo", job, job)
            devices = app.state.client_devices
            grants = []
            for revoked in (False, True):
                device, bearer = devices.issue(
                    name="test",
                    channels=["cli"],
                    permissions=["results"],
                    computer="pc",
                    ttl_minutes=1,
                )
                grants.append(bearer)
                if revoked:
                    assert devices.revoke(device.id)
            print("READY " + json.dumps([port, grants]), flush=True)
            command = (await asyncio.to_thread(sys.stdin.readline)).strip()
            if command == "maintenance":
                core.prepare_maintenance()
            if command == "sent":
                store.finish_job("recoverable", JobStatus.COMPLETED, answer="one answer")
                assert store._conn.execute("PRAGMA wal_checkpoint(FULL)").fetchone()[0] == 0
                assert store.deliveries.claim("bot", "recoverable")
                store.deliveries.acknowledge("bot", "recoverable", last=True)
                assert store.deliveries.get("bot", "recoverable")["state"] == "delivered"
                os._exit(25)
            if command in {"crash", "maintenance"}:
                os._exit(25)
            server.should_exit = True
            await serving


@contextmanager
def _child(path, listener=None):
    def ready():
        for line in child.stdout:
            if line.startswith("READY "):
                return json.loads(line[6:])
        raise RuntimeError("test primary exited before ready")

    with (
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                *([json.dumps(listener)] if listener else []),
            ],
            cwd=path,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(
                    [
                        str(Path(__file__).resolve().parents[1]),
                        str(Path(__file__).resolve().parents[2] / "src"),
                    ]
                ),
            },
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as child,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        try:
            port, grants = pool.submit(ready).result(timeout=30)
            yield child, config(path, port, listener), grants
        finally:
            if child.poll() is None:
                child.stdin.close()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


@pytest.mark.parametrize("event", ["stop", "maintenance", "crash"])
async def test_real_process_exit_preserves_ownership_and_history(tmp_path, event, monkeypatch):
    from acp_gateway import standby

    # Both authenticate over the actual local owner API before either can act.
    enrolled = threading.Barrier(3, timeout=20)
    observe = standby._wait_for_exit

    def track(exited):
        enrolled.wait()
        observe(exited)

    monkeypatch.setattr(standby, "_wait_for_exit", track)
    with ThreadPoolExecutor(max_workers=2) as pool, _child(tmp_path) as (child, cfg, grants):
        waiters = [pool.submit(standby.wait_for_owner, cfg) for _ in range(2)]
        enrolled.wait()
        if event == "crash":
            if sys.platform == "linux":
                child.send_signal(signal.SIGSTOP)
            try:
                # The primary is unresponsive but still owns the directory.
                with pytest.raises(TimeoutError):
                    waiters[0].result(timeout=0.7)
                assert not waiters[1].done()
                with pytest.raises(ValueError, match="already owns"), configured_app(cfg):
                    pytest.fail("overlapping primary")
            finally:
                if sys.platform == "linux":
                    child.send_signal(signal.SIGCONT)
        child.stdin.write(event + "\n")
        child.stdin.flush()
        assert child.wait(timeout=20) == (0 if event == "stop" else 25)
        tickets = [w.result(timeout=15) for w in waiters]
    if event != "crash":
        assert tickets == [None, None]
        return

    first, second = tickets
    assert first is not None and second == first
    with configured_app(cfg, takeover=first) as app:
        run = app.state.dispatcher_run
        assert run.role == "promoted"
        assert standby.read_ticket(cfg) is None
        with pytest.raises(ValueError, match="already owns"), configured_app(cfg, takeover=second):
            pytest.fail("two promotions")
        with pytest.raises(ValueError, match="already owns"), configured_app(cfg):
            pytest.fail("late primary stole ownership")
        core = app.state.core
        await core.start()
        try:
            run.ready()
            new = standby.read_ticket(cfg)
            assert new.generation != first.generation
            assert not app.state.client_devices.list_active()
            for grant in grants:
                assert app.state.client_devices.authenticate(f"Bearer {grant}".encode()) is None
            store = core.store
            for job in ("unknown", "recoverable"):
                assert store.job(job).status is JobStatus.INTERRUPTED
                assert not store.recovery.saved(job)
            epoch = uuid4()
            store.computers.connection_opened("pc", epoch, ["echo"])
            due = store.recovery.due("pc", 1)
            assert [(t.job_id, a) for t, a in due] == [("recoverable", "read"), ("unknown", "read")]
            ref = due[0][0]
            assert not store.recovery.accept("pc", 2, epoch, ref, "wrong")
            assert store.recovery.accept("pc", 1, epoch, ref, "one saved result")
            assert not store.recovery.accept("pc", 1, epoch, ref, "second result")
            assert store.recovery.saved("recoverable") == "one saved result"
            assert store.recovery.saved("unknown") is None
            assert not core.maintenance_status()["running_jobs"]
        finally:
            run.stop()
            await core.close()
    with pytest.raises(ValueError), configured_app(cfg, takeover=second):
        pytest.fail("stale generation")
    with configured_app(cfg) as next_primary:
        assert next_primary.state.core.store.recovery.saved("recoverable") == "one saved result"


@pytest.mark.parametrize("loss", ["missing", "replaced", "empty", "kept"])
def test_crash_never_revives_a_completed_delivery_from_a_stale_checkpoint(tmp_path, loss):
    from acp_gateway import standby

    with _child(tmp_path) as (child, cfg, _):
        ticket = standby.read_ticket(cfg)
        standby._confirm(cfg, ticket)
        child.stdin.write("sent\n")
        child.stdin.flush()
        assert child.wait(timeout=20) == 25
    wal = tmp_path / "gateway.db-wal"
    assert wal.stat().st_size > 32
    if loss == "kept":
        with configured_app(cfg, takeover=ticket) as app:
            assert app.state.core.store.deliveries.get("bot", "recoverable")["state"] == "delivered"
        return
    if loss == "empty":
        wal.write_bytes(b"")
    else:
        saved = tmp_path / "saved-wal"
        wal.rename(saved)
        if loss == "replaced":
            wal.touch(mode=0o600)
            wal.write_bytes(saved.read_bytes())
    with pytest.raises(ValueError), configured_app(cfg, takeover=ticket) as app:
        state = app.state.core.store.deliveries.get("bot", "recoverable")["state"]
        pytest.fail(f"took over after WAL loss with state {state}")
    if loss == "missing":
        assert not wal.exists()


if __name__ == "__main__":
    asyncio.run(_primary())
