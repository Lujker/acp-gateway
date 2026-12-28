"""Durable confirmation, owner binding and exactly-once mailbox admission."""

import asyncio
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from acp_gateway.connectors.protocol import InstallationReport, UpdateOperation, UpdateRequest
from acp_gateway.core import GatewayError
from acp_gateway.update_journal import Journal
from acp_gateway.update_service import LocalUpdates, UpdateService
from acp_gateway.updates import UpdateInventory


def info():
    return InstallationReport(
        installed_version="0.2.0", manager="uv", source="registry", platform="linux"
    )


@pytest.fixture
def operations(tmp_path, monkeypatch):
    config = SimpleNamespace(
        settings=SimpleNamespace(
            updates=SimpleNamespace(enabled=True, spool_dir=tmp_path / "spool"),
            resolved_data_dir=lambda: tmp_path,
        )
    )
    local = LocalUpdates(config, role="dispatcher", target="dispatcher")
    monkeypatch.setattr("acp_gateway.update_service.installation_report", lambda **kw: info())
    spool = Journal(local.path)
    spool.set_worker(
        {"published": time.time(), "role": "dispatcher", "target": "dispatcher", "backend": "uv"}
    )
    inventory = UpdateInventory(package_lookup=lambda version: True, local_report=local.report)
    inventory.latest = "0.3.0"
    journal = Journal(tmp_path / "control.db")
    service = UpdateService(inventory, journal, local)
    yield service, spool, config
    journal.close()
    spool.close()


async def test_confirmation_is_durable_owner_bound_and_single_admission(operations, tmp_path):
    service, spool, _ = operations
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    assert not spool.unfinished()
    reopened = Journal(tmp_path / "control.db")
    assert reopened.get(row["id"])["version"] == "0.3.0"
    reopened.close()
    with pytest.raises(GatewayError):
        await service.confirm("other", row["id"])
    results = await asyncio.gather(*(service.confirm("owner", row["id"]) for _ in range(5)))
    assert all(r["status"] in {"dispatching", "queued"} for r in results)
    assert len(spool.unfinished()) == 1
    assert spool.unfinished()[0]["version"] == "0.3.0"
    await service.status("owner", row["id"])
    assert len(spool.unfinished()) == 1
    spool.transition(row["id"], ("queued",), "succeeded")
    assert (await service.status("owner", row["id"]))["status"] == "succeeded"


@pytest.mark.parametrize("change", ["cancel", "expiry", "disabled", "version"])
async def test_stale_or_cancelled_confirmation_does_not_queue(operations, change):
    service, spool, config = operations
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    if change == "cancel":
        service.cancel("owner", row["id"])
    elif change == "expiry":
        service.journal.conn.execute("UPDATE operations SET expires=0")
    elif change == "disabled":
        config.settings.updates.enabled = False
    else:
        service.local.report = lambda: info().model_copy(
            update={"installed_version": "0.2.1", "can_update": True}
        )
    result = await service.confirm("owner", row["id"])
    assert result["status"] == "cancelled"
    assert not spool.unfinished()


async def test_lost_ack_becomes_unknown_and_status_never_replays(operations):
    service, spool, _ = operations
    calls = []
    original = service._dispatch

    async def lost(row, action):
        calls.append(action)
        result = await original(row, action)
        if action == "execute":
            raise TimeoutError
        return result

    service._dispatch = lost
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    assert (await service.confirm("owner", row["id"]))["status"] == "unknown"
    await service.confirm("owner", row["id"])
    assert calls == ["execute"]
    assert (await service.status("owner", row["id"]))["status"] == "queued"
    assert calls == ["execute", "status"] and len(spool.unfinished()) == 1


@pytest.mark.parametrize("reason", ["disabled", "worker_stopped", "expired"])
def test_connector_admission_denial_is_durable_and_cannot_later_replay(operations, reason):
    service, spool, config = operations
    if reason == "disabled":
        config.settings.updates.enabled = False
    elif reason == "worker_stopped":
        spool.set_worker({"published": 0})
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() - 1 if reason == "expired" else time.time() + 60),
    )
    result = service.local.request(request)
    assert result.status == "failed" and result.reason == reason
    config.settings.updates.enabled = True
    assert service.local.request(request) == result
    assert not spool.unfinished()


def test_same_operation_id_with_changed_parameters_is_rejected(operations):
    service, spool, _ = operations
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() + 60),
    )
    assert service.local.request(request).status == "queued"
    assert (
        service.local.request(request.model_copy(update={"target_version": "0.4.0"})).reason
        == "conflict"
    )
    assert len(spool.unfinished()) == 1


def test_updater_readiness_distinguishes_absent_stale_and_wrong_scope(operations):
    service, spool, _ = operations
    assert service.local.readiness("uv") == "ready"
    spool.set_worker(
        {
            "published": time.time() - 30,
            "role": "dispatcher",
            "target": "dispatcher",
            "backend": "uv",
        }
    )
    assert service.local.readiness("uv") == "heartbeat_stale"
    spool.set_worker(
        {"published": time.time(), "role": "connector", "target": "other", "backend": "uv"}
    )
    assert service.local.readiness("uv") == "scope_mismatch"
    spool.set_worker({"published": 0})
    assert service.local.readiness("uv") == "worker_stopped"


@pytest.mark.parametrize(
    "activity,reason",
    [
        ({"uncertain_sessions": 1}, "activity_uncertain"),
        ({"reserved": True}, "maintenance_reserved"),
        ({"unsupported_agents": 1}, "agent_unsupported"),
        (None, "activity_unknown"),
    ],
)
def test_local_admission_persists_sanitized_reason_without_replay(operations, activity, reason):
    service, spool, _ = operations
    service.local.idle_check = lambda: False
    service.local.activity_status = lambda: activity
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() + 60),
    )
    result = service.local.request(request)
    assert (result.status, result.reason) == ("failed", reason)
    service.local.idle_check = lambda: True
    assert service.local.request(request).reason == reason
    assert not spool.unfinished()


def test_activity_check_failure_is_a_durable_safe_refusal(operations):
    service, spool, _ = operations

    def failed():
        raise RuntimeError("private detail")

    service.local.idle_check = failed
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() + 60),
    )
    result = service.local.request(request)
    assert (result.status, result.reason) == ("failed", "activity_unknown")
    assert not spool.unfinished()


@pytest.mark.parametrize(
    "supports_diagnostics,expected", [(False, "busy"), (True, "activity_uncertain")]
)
async def test_legacy_update_peer_receives_compatible_reason(supports_diagnostics, expected):
    from acp_gateway.connectors.relay import RelayPeer

    operation = uuid4()
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=operation,
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() + 60),
    )
    peer = RelayPeer(
        None,
        request.epoch,
        [],
        update_handler=lambda _: UpdateOperation(
            operation=operation, status="failed", reason="activity_uncertain"
        ),
        runtime_diagnostics=supports_diagnostics,
    )
    sent = []

    async def send(frame):
        sent.append(frame)

    peer.send = send
    await peer._operate_update(request)
    assert sent[0].result.reason == expected


def test_busy_denial_does_not_become_an_implicit_queue_later(operations):
    service, spool, _ = operations
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=float(time.time() + 60),
    )
    service.local.request(request)
    second = request.model_copy(update={"operation": uuid4()})
    assert service.local.request(second).reason == "busy"
    spool.transition(request.operation, ("queued",), "succeeded")
    assert service.local.request(second).reason == "busy"
    assert not spool.unfinished()


async def test_connector_epoch_change_between_prepare_and_confirm_refuses_start(operations):
    service, _, _ = operations
    binding = [str(uuid4())]
    calls = []

    async def target(role, name):
        return info().model_copy(update={"can_update": True}), binding[0]

    async def dispatch(row, action):
        calls.append(action)
        return UpdateOperation(operation=uuid4(), status="queued")

    service._target = target
    service._dispatch = dispatch
    row = await service.prepare("owner", "connector", "home")
    binding[0] = str(uuid4())
    assert (await service.confirm("owner", row["id"]))["reason"] == "stale"
    assert not calls


async def test_docker_version_must_be_prepared_and_local_policy_rechecked(operations, monkeypatch):
    service, spool, _ = operations
    monkeypatch.setattr(
        "acp_gateway.update_service.installation_report",
        lambda **kw: info().model_copy(update={"manager": "docker"}),
    )
    service.inventory.image_lookup = lambda version: "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64
    pulse = {
        "published": time.time(),
        "role": "dispatcher",
        "target": "dispatcher",
        "backend": "docker",
        "versions": [],
    }
    spool.set_worker(pulse)
    with pytest.raises(GatewayError, match="не подготовлена"):
        await service.prepare("owner", "dispatcher", "dispatcher")
    pulse["versions"] = ["0.3.0"]
    spool.set_worker(pulse)
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    pulse["versions"] = []
    spool.set_worker(pulse)
    result = await service.confirm("owner", row["id"])
    assert result["status"] == "failed" and result["reason"] == "version_not_allowed"
    assert not spool.unfinished()


async def test_unpublished_docker_version_cannot_create_confirmation(operations):
    service, spool, _ = operations
    service.local.report = lambda: info().model_copy(
        update={"manager": "docker", "can_update": True}
    )
    service.local.version_allowed = lambda version: True
    service.inventory.image_lookup = lambda version: None
    with pytest.raises(GatewayError, match="артефакт"):
        await service.prepare("owner", "dispatcher", "dispatcher")
    assert not service.journal.recent(actor="owner")
    assert not spool.unfinished()


def test_official_worker_does_not_need_per_release_allowlist(operations, monkeypatch):
    from acp_gateway import update_service

    service, spool, _ = operations
    spool.set_worker(
        {
            "published": time.time(),
            "role": "dispatcher",
            "target": "dispatcher",
            "backend": "docker",
            "versions": [],
            "delivery": "official",
        }
    )
    monkeypatch.setattr(
        update_service,
        "official_image",
        lambda version: "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64,
        raising=False,
    )
    assert service.local.version_allowed("0.3.0")


def test_busy_admission_is_persisted_not_a_deferred_queue(operations):
    _service, spool, cfg = operations
    local = LocalUpdates(cfg, role="dispatcher", target="dispatcher", idle_check=lambda: False)
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=time.time() + 60,
    )
    assert local.request(request).reason == "busy"
    assert not spool.unfinished()
    local.idle_check = lambda: True
    assert local.request(request).status == "failed"
    assert not spool.unfinished()


async def test_container_registry_lookup_never_blocks_owner_loop(operations, monkeypatch):
    import threading

    service, spool, _ = operations
    owner = threading.get_ident()
    probes, activity_checks = [], []

    def official(version):
        probes.append(threading.get_ident())
        return "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64

    monkeypatch.setattr("acp_gateway.update_service.official_image", official)
    monkeypatch.setattr(
        "acp_gateway.update_service.installation_report",
        lambda **kw: info().model_copy(update={"manager": "docker"}),
    )
    service.local.idle_check = lambda: activity_checks.append(threading.get_ident()) or True
    service.inventory.image_lookup = service.local.version_allowed
    spool.set_worker(
        {
            "role": "dispatcher",
            "target": "dispatcher",
            "backend": "docker",
            "delivery": "official",
            "versions": [],
            "published": time.time(),
        }
    )
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    assert (await service.confirm("owner", row["id"]))["status"] == "queued"
    assert probes and owner not in probes
    assert activity_checks == [owner]


def test_checking_worker_readiness_never_writes_or_reinitializes_spool(operations, monkeypatch):
    service, spool, _ = operations

    def unexpected(*args, **kwargs):
        pytest.fail("read-only check opened a writable Journal")

    monkeypatch.setattr(Journal, "_initialize", unexpected)
    assert service.local.readiness("uv") == "ready"
    assert service.local.version_allowed("0.3.0")
    assert spool.worker()["backend"] == "uv"


async def test_status_while_confirmation_is_pending_does_not_report_lost_update(
    operations, monkeypatch
):
    service, _, _ = operations
    row = await service.prepare("owner", "dispatcher", "dispatcher")
    started, finish = asyncio.Event(), asyncio.Event()
    original = service._dispatch

    async def blocked(operation, action):
        if action == "execute":
            started.set()
            await finish.wait()
        return await original(operation, action)

    monkeypatch.setattr(service, "_dispatch", blocked)
    pending = asyncio.create_task(service.confirm("owner", row["id"]))
    try:
        await started.wait()
        current = await service.status("owner", row["id"])
    finally:
        finish.set()
        result = await pending
    assert current["status"] == "dispatching"
    assert result["status"] == "queued"


def test_unknown_status_does_not_create_a_mailbox(tmp_path):
    cfg = SimpleNamespace(
        settings=SimpleNamespace(
            updates=SimpleNamespace(enabled=True, spool_dir=tmp_path / "empty")
        )
    )
    local = LocalUpdates(cfg, role="dispatcher", target="dispatcher")
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="status",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=time.time() + 60,
    )
    assert local.request(request).status == "not_found"
    assert not local.path.parent.exists()


def test_expired_after_registry_lookup_does_not_queue(operations, monkeypatch):
    service, spool, _ = operations
    request = UpdateRequest(
        epoch=uuid4(),
        request=uuid4(),
        operation=uuid4(),
        action="execute",
        actor="owner",
        target_version="0.3.0",
        current_version="0.2.0",
        expires=time.time() + 60,
    )

    def delayed(*_):
        monkeypatch.setattr(
            "acp_gateway.update_service.time", SimpleNamespace(time=lambda: request.expires + 1)
        )
        return True

    monkeypatch.setattr(service.local, "_allows", delayed)
    result = service.local.request(request)
    assert (result.status, result.reason) == ("failed", "expired")
    assert not spool.unfinished()


def test_updater_diagnose_and_status_only_read_mailbox(operations, tmp_path, monkeypatch, capsys):
    import json

    from acp_gateway import updater_recovery, updater_service

    service, spool, _ = operations
    policy = {
        "backend": "uv",
        "role": "dispatcher",
        "target": "dispatcher",
        "spool_dir": str(service.local.path.parent),
    }
    for module in (updater_recovery, updater_service):
        monkeypatch.setattr(module, "load_policy", lambda path: policy)
    monkeypatch.setattr(updater_recovery, "version_info", lambda p: {"version": "0.2.0"})
    monkeypatch.setattr(updater_recovery, "health", lambda p: None)
    monkeypatch.setattr(updater_service, "_control", lambda *a: None)
    policy_path = tmp_path / "updater.json"
    timestamp = service.local.path.stat().st_mtime_ns
    assert updater_recovery.diagnose(policy_path) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["worker_ready"] is True and data["health"] == "healthy"
    spool.set_worker({"published": 0})
    assert updater_recovery.diagnose(policy_path) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["worker_ready"] is False and data["health"] == "healthy"
    assert updater_service.manage("status", policy_path) == 0
    assert service.local.path.stat().st_mtime_ns == timestamp


@pytest.mark.parametrize(
    ("active", "expected"), [(False, ("queued", "")), (True, ("failed", "busy"))]
)
async def test_connector_relay_reads_shell_journal_on_its_owner_thread(
    operations, tmp_path, active, expected
):
    from acp_gateway.connectors.maintenance import ConnectorMaintenance, can_reserve
    from acp_gateway.connectors.relay import RelayPeer
    from acp_gateway.connectors.shell_service import LocalShell

    _, spool, cfg = operations
    maintenance = ConnectorMaintenance([], {})
    shell = LocalShell(
        tmp_path / "private" / "shell.db",
        profiles=lambda: [],
        authorize=lambda *a: False,
        admission=maintenance.check_admission,
    )
    maintenance.services.append(shell)
    updates = LocalUpdates(
        cfg,
        role="connector",
        target="home",
        idle_check=lambda: can_reserve(maintenance.status()),
        activity_status=maintenance.status,
    )
    try:
        if active:
            shell.journal.reserve(
                uuid4(),
                actor="telegram:1",
                alias="codex",
                session_id="demo",
                cwd=str(tmp_path),
                command="unused",
            )
        spool.set_worker(
            {"published": time.time(), "role": "connector", "target": "home", "backend": "uv"}
        )
        request = UpdateRequest(
            epoch=uuid4(),
            request=uuid4(),
            operation=uuid4(),
            action="execute",
            actor="owner",
            target_version="0.3.0",
            current_version="0.2.0",
            expires=time.time() + 180,
        )
        peer = RelayPeer(
            None, request.epoch, [], update_handler=updates.request_async, runtime_diagnostics=True
        )
        sent = []

        async def send(frame):
            sent.append(frame.result)

        peer.send = send
        await peer._operate_update(request)
        await peer._operate_update(
            request.model_copy(update={"action": "status", "request": uuid4()})
        )
        assert [(result.status, result.reason) for result in sent] == [expected, expected]
        assert len(spool.unfinished()) == int(not active)
    finally:
        await shell.close()
