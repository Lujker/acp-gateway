"""Background work needs an explicit queue, an unchanged pairing and local permission."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from acp_gateway.cli.main import main
from acp_gateway.config import Settings, load_config
from acp_gateway.connectors.launch import ConnectorLaunch
from acp_gateway.connectors.maintenance import ConnectorMaintenance
from acp_gateway.connectors.offline import execute
from fakes.offline import SAMPLE, TOKEN, enrolled, report


def worker_setup(tmp_path):
    cfg = enrolled(tmp_path)
    path = cfg.config_path
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["connector"] = {"offline_worker": True}
    path.write_text(json.dumps(settings), encoding="utf-8")
    return load_config(path)


def new_task(cfg, queued=True):
    task = execute(cfg, "prepare")["task_id"]
    if queued:
        assert execute(cfg, "queue", task_id=task)["state"] == "queued"
    return task


def make_worker(cfg, maintenance, token=TOKEN):
    from acp_gateway.connectors.offline_worker import OfflineWorker

    return OfflineWorker(cfg, ConnectorLaunch.from_saved(cfg), token, maintenance)


def test_second_opt_in_and_no_worker_on_transit(tmp_path):
    cfg = enrolled(tmp_path)
    assert not cfg.settings.connector.offline_worker
    execute(cfg, "enable")
    with pytest.raises(ValueError, match="offline_worker"):
        execute(cfg, "queue", task_id=new_task(cfg, False))
    with pytest.raises(ValueError):
        Settings(connector={"offline_worker": "true"})
    relay = enrolled(tmp_path, relay=True).settings.connector.mesh
    with pytest.raises(ValueError, match="relay_only"):
        Settings(connector={"offline_worker": True, "mesh": relay})


async def test_worker_skips_prepared_and_respects_cancellation_and_maintenance(tmp_path):
    cfg = worker_setup(tmp_path)
    maintain = ConnectorMaintenance([], {})
    worker = make_worker(cfg, maintain)
    maintain.services.append(worker)
    assert not await worker.poll()
    execute(cfg, "enable")
    report(tmp_path)
    untouched = new_task(cfg, False)
    cancelled = new_task(cfg)
    execute(cfg, "cancel", task_id=cancelled)
    job = new_task(cfg)
    assert execute(cfg, "queue", task_id=job)["state"] == "queued"
    assert execute(cfg, "results")["tasks"][0]["task_id"] == cancelled
    assert len(execute(cfg, "results")["tasks"]) == 1
    token = maintain.apply("prepare")["token"]
    assert not await worker.poll()
    assert execute(cfg, "show", task_id=job)["state"] == "queued"
    maintain.apply("resume", token)
    assert await worker.poll()
    assert not await worker.poll()
    assert maintain.status()["idle_observed"]
    assert execute(cfg, "show", task_id=untouched)["state"] == "prepared"
    assert execute(cfg, "show", task_id=job)["result"] == SAMPLE
    assert execute(cfg, "show", task_id=cancelled)["state"] == "cancelled"


async def test_fence_rotated_pairing_and_expired_queued_work(tmp_path, monkeypatch):
    cfg = worker_setup(tmp_path)
    now = [1798000000]
    monkeypatch.setattr("acp_gateway.connectors.offline.now", lambda: now[0])
    execute(cfg, "enable", ttl=60)
    job = new_task(cfg)
    maintain = ConnectorMaintenance([], {})
    wrong = make_worker(cfg, maintain, token="other")
    assert not await wrong.poll()
    good = make_worker(cfg, maintain)
    path = tmp_path / "computer.key"
    path.write_text("acpc_" + "A" * 43, encoding="ascii")
    assert not await good.poll()
    path.write_text(TOKEN, encoding="ascii")
    assert execute(cfg, "show", task_id=job)["state"] == "queued"
    now[0] += 60
    assert not await good.poll()
    execute(cfg, "enable")
    assert not await good.poll()
    assert execute(cfg, "show", task_id=job)["state"] == "expired"
    revoke = new_task(cfg)
    execute(cfg, "disable")
    execute(cfg, "enable")
    assert not await good.poll()
    assert execute(cfg, "show", task_id=revoke)["state"] == "cancelled"


@pytest.mark.parametrize("stops", [1, 3])
async def test_stop_waits_for_the_only_active_local_action(tmp_path, monkeypatch, stops):
    cfg = worker_setup(tmp_path)
    execute(cfg, "enable")
    job = new_task(cfg)
    maintain = ConnectorMaintenance([], {})
    worker = make_worker(cfg, maintain)
    maintain.services.append(worker)
    entered = threading.Event()
    release = threading.Event()

    def hold(*a):
        entered.set()
        assert release.wait(25)
        return SAMPLE

    monkeypatch.setattr("acp_gateway.connectors.offline.read_report", hold)
    task = asyncio.create_task(worker.watch())
    try:
        assert await asyncio.to_thread(entered.wait, 15)
        assert maintain.status()["pending_requests"] == 1
        with pytest.raises(ValueError, match="busy"):
            maintain.apply("prepare")
        states = []
        for _ in range(stops):
            task.cancel()
            await asyncio.sleep(0.01)
            states.append((task.done(), maintain.status()["pending_requests"]))
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert states == [(False, 1)] * stops
    assert maintain.status()["idle_observed"]
    assert execute(cfg, "run", task_id=job)["result"] == SAMPLE


def test_real_connector_consumes_local_queue_while_dispatcher_absent(tmp_path, monkeypatch, capsys):
    cfg = worker_setup(tmp_path)
    execute(cfg, "enable")
    report(tmp_path)
    job = new_task(cfg, False)
    assert main(["--config", str(cfg.config_path), "offline", "queue", job, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "queued"
    observed = threading.Event()
    from acp_gateway.connectors import offline

    original = offline.read_report

    def capture(*args):
        data = original(*args)
        observed.set()
        return data

    async def no_server(url, **options):
        assert "offline_worker" not in options
        assert await asyncio.to_thread(observed.wait, 20)

    async def wait(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(offline, "read_report", capture)
    monkeypatch.setattr("acp_gateway.connectors.commands.run_connector", no_server)
    monkeypatch.setattr("acp_gateway.connectors.commands.watch_stop", wait)
    monkeypatch.setattr("acp_gateway.connectors.maintenance.watch", wait)
    monkeypatch.setattr(
        "acp_gateway.update_bootstrap.ensure_updates",
        lambda *a, **k: SimpleNamespace(ready=True, reason="fixture"),
    )
    assert (
        main(
            [
                "--config",
                str(cfg.config_path),
                "connector",
                "--dispatcher-url",
                "wss://desk.example.org/connect",
                "--computer-id",
                "home",
                "--token-file",
                str(tmp_path / "computer.key"),
            ]
        )
        == 0
    )
    assert observed.is_set()
    assert execute(cfg, "show", task_id=job)["result"] == SAMPLE


async def test_worker_rechecks_local_flag_and_directory_before_offline_work(tmp_path):
    cfg = worker_setup(tmp_path)
    execute(cfg, "enable")
    job = new_task(cfg)
    report(tmp_path)
    worker = make_worker(cfg, ConnectorMaintenance([], {}))
    path = cfg.config_path
    original = path.read_text(encoding="utf-8")
    settings = json.loads(original)
    settings["connector"] = {"offline_worker": False}
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert not await worker.poll()
    settings["connector"]["offline_worker"] = True
    settings["data_dir"] = str(tmp_path / "other")
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert not await worker.poll()
    assert execute(cfg, "show", task_id=job)["state"] == "queued"
    path.write_text(original, encoding="utf-8")
    assert await worker.poll()
    assert execute(cfg, "show", task_id=job)["result"] == SAMPLE


async def test_worker_recovers_after_an_incomplete_yaml_edit(tmp_path):
    cfg = worker_setup(tmp_path)
    execute(cfg, "enable")
    job = new_task(cfg)
    report(tmp_path)
    maintenance = ConnectorMaintenance([], {})
    worker = make_worker(cfg, maintenance)
    maintenance.services.append(worker)
    original = cfg.config_path.read_text(encoding="utf-8")
    cfg.config_path.write_text("connector: [", encoding="utf-8")
    assert not await worker.poll()
    assert maintenance.status()["idle_observed"]
    assert execute(cfg, "show", task_id=job)["state"] == "queued"
    cfg.config_path.write_text(original, encoding="utf-8")
    assert await worker.poll()
    assert execute(cfg, "show", task_id=job)["result"] == SAMPLE
