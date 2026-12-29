"""Fail closed when the owner, installation or persistent state cannot be proved."""

import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from acp_gateway.config import AppConfig, SecretStore, Settings
from acp_gateway.daemon import configured_app
from acp_gateway.storage import Store


def config(path, *, token=None, **gateway):
    return AppConfig(
        Settings(data_dir=path, gateway={"local_standby": True, **gateway}),
        SecretStore({"ACPGW_API_TOKEN": token or "standby-test-only"}),
        None,
        None,
    )


def test_standby_defaults_off_and_never_opens_or_migrates_on_enrollment(tmp_path):
    assert Settings().gateway.local_standby is False
    with pytest.raises(ValueError):
        config(tmp_path, local_standby="yes")
    from acp_gateway.standby import wait_for_owner

    data = tmp_path / "do-not-create"
    with pytest.raises(ValueError, match="local_standby"):
        wait_for_owner(config(data, local_standby=False))
    with pytest.raises(ValueError):
        wait_for_owner(config(data))
    assert not data.exists()
    data.mkdir(mode=0o700)
    db = data / "gateway.db"
    db.touch(mode=0o600)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA user_version=11")
    with pytest.raises(ValueError):
        wait_for_owner(config(data))
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (11,)
        assert not conn.execute("SELECT name FROM sqlite_master").fetchall()


async def test_ready_uses_owner_only_local_proof_and_maintenance_revokes_it(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    monkeypatch.setattr(
        "acp_gateway.update_bootstrap.ensure_updates", lambda *a, **k: SimpleNamespace(ready=True)
    )
    from acp_gateway.standby import read_ticket

    with configured_app(cfg) as app:
        run = app.state.dispatcher_run
        assert run.phase == "starting"
        assert read_ticket(cfg) is None
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer standby-test-only"},
            ) as client,
        ):
            ticket = read_ticket(cfg)
            assert ticket is not None and ticket.pid == os.getpid()
            assert ticket.proof not in repr(ticket)
            assert "standby-test-only" not in repr(ticket)
            assert read_ticket(config(tmp_path, token="different")).proof != ticket.proof
            assert read_ticket(config(tmp_path, port=45327)).proof != ticket.proof
            status = await client.get("/health")
            assert status.json()["gateway"]["standby"] == {"phase": "ready", "role": "primary"}
            assert ticket.proof not in status.text and ticket.generation not in status.text
            path = "/standby/check"
            request, expected = ticket.challenge("a" * 32)
            headers = {"Authorization": request}
            reply = await client.post(path, headers=headers)
            assert reply.status_code == 204
            assert reply.headers["ACP-Standby"] == expected
            assert reply.headers["cache-control"] == "no-store" and not reply.content
            for other in ("/health", "/api/v1/tasks", "/client-sessions", "/maintenance"):
                assert (await client.get(other, headers=headers)).status_code == 401
            assert (
                await client.post("/client-sessions", headers=headers, json={})
            ).status_code == 401
            for override, code in [
                ({"Authorization": "Bearer device-grant"}, 401),
                ({"Authorization": "Bearer standby-test-only"}, 401),
                ({"Authorization": request[:-64] + expected}, 401),
                ({"Forwarded": "for=127.0.0.1"}, 403),
                ({"Origin": "http://127.0.0.1"}, 403),
            ]:
                response = await client.post(path, headers=headers | override)
                assert response.status_code == code
                assert ticket.proof not in response.text
                assert "ACP-Standby" not in response.headers
            assert (
                await client.post(path, headers=headers, content=b" " * 8193)
            ).status_code == 413
            assert (await client.get(path, headers=headers)).status_code == 400
            assert (await client.post(path + "?other=1", headers=headers)).status_code == 400
            reserved = (await client.post("/maintenance/prepare")).json()["token"]
            assert read_ticket(cfg) is None and run.phase == "maintenance"
            assert (await client.post(path, headers=headers)).status_code == 401
            assert (await client.post("/maintenance/resume", json={"token": "bad"})).is_error
            assert read_ticket(cfg) is None
            app.state.core.resume_maintenance(reserved)
            assert read_ticket(cfg) == ticket
        assert run.phase == "stopped"
    assert read_ticket(cfg) is None
    for file in tmp_path.glob("gateway.db*"):
        assert ticket.proof.encode() not in file.read_bytes()
        assert b"standby-test-only" not in file.read_bytes()


def test_enrollment_rejects_self_and_a_missing_or_disabled_owner(tmp_path):
    from acp_gateway.standby import wait_for_owner

    cfg = config(tmp_path)
    with configured_app(cfg) as app:
        with pytest.raises(ValueError, match="ready"):
            wait_for_owner(cfg)
        app.state.dispatcher_run.ready()
        with pytest.raises(ValueError, match="same process"):
            wait_for_owner(cfg)
    with configured_app(config(tmp_path, local_standby=False)) as normal:
        assert normal.state.dispatcher_run is None
        with pytest.raises(ValueError):
            wait_for_owner(cfg)


def test_promotion_rejects_a_different_profile_generation_and_restored_copy(tmp_path):
    from acp_gateway.standby import read_ticket

    cfg = config(tmp_path)
    with configured_app(cfg) as app:
        app.state.dispatcher_run.ready()
        ticket = read_ticket(cfg)
        with pytest.raises(ValueError, match="already owns"), configured_app(cfg, takeover=ticket):
            pytest.fail("two owners")
    for changed in (
        config(tmp_path, port=43210),
        config(tmp_path, token="rotated"),
        config(tmp_path, local_standby=False),
        config(tmp_path / "other"),
    ):
        with pytest.raises(ValueError), configured_app(changed, takeover=ticket):
            pytest.fail("changed owner")
    assert not (tmp_path / "other").exists()
    with (
        pytest.raises(ValueError),
        configured_app(cfg, takeover=replace(ticket, generation="f" * 32)),
    ):
        pytest.fail("different generation")
    db = tmp_path / "gateway.db"
    old = tmp_path / "old"
    db.rename(old)
    with pytest.raises(ValueError), configured_app(cfg, takeover=ticket):
        pytest.fail("created database")
    assert not db.exists()
    db.touch(mode=0o600)
    db.write_bytes(old.read_bytes())
    with pytest.raises(ValueError), configured_app(cfg, takeover=ticket):
        pytest.fail("restored copy")


@pytest.mark.parametrize("bad", ["missing", "future", "older", "corrupt", "wal"])
def test_takeover_reopens_only_existing_current_sound_wal_database(tmp_path, bad):
    db = tmp_path / "gateway.db"
    if bad != "missing":
        with closing(Store.open(db)) as store:
            version = store.schema_version
        with closing(sqlite3.connect(db)) as conn:
            if bad == "wal":
                conn.execute("PRAGMA journal_mode=delete")
            elif bad != "corrupt":
                conn.execute(f"PRAGMA user_version={version + (1 if bad == 'future' else -1)}")
        if bad == "corrupt":
            db.write_bytes(b"not a database")
    with pytest.raises(ValueError):
        Store.reopen_for_takeover(tmp_path)
    if bad == "missing":
        assert not db.exists()
    elif bad == "corrupt":
        assert db.read_bytes() == b"not a database"
    else:
        with closing(sqlite3.connect(db)) as conn:
            if bad == "wal":
                assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            else:
                assert conn.execute("PRAGMA user_version").fetchone()[0] != version


def test_reject_unsafe_environment_before_touching_existing_database(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    monkeypatch.setattr("acp_gateway.updates.in_container", lambda: True)
    with pytest.raises(ValueError, match="container"), configured_app(cfg):
        pytest.fail("accepted container")
    assert not (tmp_path / "gateway.db").exists()
    monkeypatch.setattr("acp_gateway.updates.in_container", lambda: False)
    (tmp_path / "sibling").touch(mode=0o600)
    (tmp_path / "gateway.db").hardlink_to(tmp_path / "sibling")
    with pytest.raises(ValueError), configured_app(cfg):
        pytest.fail("accepted an alias")
    assert (tmp_path / "sibling").read_bytes() == b""


def test_cli_waits_outside_installation_lease_then_reloads_before_start(tmp_path, monkeypatch):
    from acp_gateway.cli.main import main

    cfg = config(tmp_path)
    steps = []
    marker = object()

    @contextmanager
    def lease():
        steps.append("lock")
        yield
        steps.append("release")

    def wait(c):
        assert c is cfg
        steps.append("wait")
        return marker

    def serve(c, *, takeover):
        assert c is cfg and takeover is marker
        steps.append("serve")

    monkeypatch.setattr(
        "acp_gateway.config.load_config", lambda *a, **k: steps.append("load") or cfg
    )
    monkeypatch.setattr("acp_gateway.installation.runtime_lease", lease)
    monkeypatch.setattr("acp_gateway.standby.wait_for_owner", wait)
    monkeypatch.setattr("acp_gateway.daemon.serve", serve)
    assert main(["serve", "--standby"]) == 0
    assert steps == ["load", "wait", "lock", "load", "serve", "release"]
    steps.clear()
    monkeypatch.setattr("acp_gateway.standby.wait_for_owner", lambda _: None)
    assert main(["serve", "--standby"]) == 0
    assert steps == ["load"]


def test_foreign_listener_cannot_collect_reusable_credentials_or_fake_enrollment(
    tmp_path, monkeypatch
):
    from acp_gateway import standby

    cfg = config(tmp_path)
    real_client = httpx.Client
    seen = []

    def listener(request):
        seen.append((request.headers, request.content))
        return httpx.Response(200, json={"ready": True})

    def local_client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return real_client(**kwargs, transport=httpx.MockTransport(listener))

    monkeypatch.setattr(standby.httpx, "Client", local_client)
    with configured_app(cfg) as app:
        app.state.dispatcher_run.ready()
        ticket = standby.read_ticket(cfg)
        for _ in range(2):
            with pytest.raises(ValueError, match="declined"):
                standby._confirm(cfg, ticket)
        assert len(seen) == 2 and seen[0] != seen[1]
        for headers, body in seen:
            wire = bytes(str(headers.raw), "ascii") + body
            assert ticket.proof.encode() not in wire
            assert b"standby-test-only" not in wire
            assert b"Bearer " not in wire


def test_planned_shutdown_revokes_standby_even_if_sqlite_write_fails(tmp_path, monkeypatch):
    from acp_gateway.standby import read_ticket

    cfg = config(tmp_path)

    def unavailable(*_):
        raise sqlite3.OperationalError("simulated busy store")

    with configured_app(cfg) as app:
        run = app.state.dispatcher_run
        run.ready()
        ticket = read_ticket(cfg)
        assert ticket is not None
        with monkeypatch.context() as scoped:
            scoped.setattr(app.state.core.store, "dispatcher_phase", unavailable)
            with pytest.raises((ValueError, sqlite3.Error)):
                run.stop()
            assert read_ticket(cfg) is None
            assert run.phase == "stopped"
    with pytest.raises(ValueError), configured_app(cfg, takeover=ticket):
        pytest.fail("guard was revoked")


def test_guard_damage_prevents_promotion_when_the_database_still_says_ready(tmp_path):
    from acp_gateway.standby import read_ticket

    cfg = config(tmp_path)
    with configured_app(cfg) as app:
        app.state.dispatcher_run.ready()
        assert read_ticket(cfg)
        with (tmp_path / "dispatcher.guard").open("r+b") as guard:
            guard.seek(1)
            guard.write(b"!" * 32)
        assert read_ticket(cfg) is None


def test_frozen_installation_is_bound_to_the_binary_not_an_extraction_path(tmp_path, monkeypatch):
    from acp_gateway import standby

    cfg = config(tmp_path)
    executable = tmp_path / "acpgw"
    executable.write_bytes(b"test binary")
    with configured_app(cfg) as app:
        app.state.dispatcher_run.ready()

        def unpack(directory):
            monkeypatch.setattr(standby.sys, "prefix", str(directory))
            monkeypatch.setattr(standby, "__file__", str(directory / "acp_gateway" / "standby.py"))
            return standby._ticket(cfg, "a" * 32, 1234)

        monkeypatch.setattr(standby.sys, "frozen", True, raising=False)
        monkeypatch.setattr(standby.sys, "executable", str(executable))
        primary = unpack(tmp_path / "_MEI1")
        assert unpack(tmp_path / "_MEI2") == primary
        executable.rename(tmp_path / "old")
        executable.write_bytes(b"new binary")
        assert unpack(tmp_path / "_MEI3") != primary


@pytest.mark.parametrize("failure", ["database", "guard"])
def test_failed_maintenance_keeps_admission_reserved_until_explicit_resume(
    tmp_path, monkeypatch, failure
):
    from acp_gateway.core import MaintenanceBlocked
    from acp_gateway.standby import read_ticket

    cfg = config(tmp_path)

    def unavailable(*_):
        raise (
            sqlite3.OperationalError("simulated busy store")
            if failure == "database"
            else OSError("guard unavailable")
        )

    with configured_app(cfg) as app:
        run = app.state.dispatcher_run
        core = app.state.core
        run.ready()
        ticket = read_ticket(cfg)
        assert ticket is not None
        with monkeypatch.context() as scoped:
            if failure == "database":
                scoped.setattr(core.store, "dispatcher_phase", unavailable)
            else:
                scoped.setattr("acp_gateway.standby.set_guard", unavailable)
            with pytest.raises(MaintenanceBlocked, match="resume"):
                core.prepare_maintenance()
            assert run.phase == "maintenance" and core.maintenance_status()["reserved"]
            assert read_ticket(cfg) is None
            with pytest.raises(MaintenanceBlocked), core.control_operation():
                pytest.fail("admission should remain blocked")
            with pytest.raises(MaintenanceBlocked, match="still reserved"):
                core.resume_maintenance(force=True)
            assert read_ticket(cfg) is None
        core.resume_maintenance(force=True)
        assert not core.maintenance_status()["reserved"]
        assert run.phase == "ready" and read_ticket(cfg) == ticket
        with core.control_operation():
            assert core.maintenance_status()["control_operations"] == 1
