"""A user chooses one completed check on the original PC. No implicit publication."""

import json
import threading
from uuid import uuid4

import pytest

from acp_gateway.config import Settings, load_config
from acp_gateway.connectors import (
    offline,
    offline_clock,
    offline_target,
)
from acp_gateway.connectors import (
    offline_agent as agent,
)
from acp_gateway.connectors import (
    offline_publication as pub,
)
from acp_gateway.connectors import (
    protocol as p,
)
from acp_gateway.connectors.offline_storage import journal
from fakes.offline import TOKEN, enrolled
from fakes.offline_agent import ALIAS, BACKEND, PIN, setup


def configure(cfg, **changes):
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw["connector"].update(changes)
    cfg.config_path.write_text(json.dumps(raw), encoding="utf-8")
    return load_config(cfg.config_path, cfg.env_file)


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = configure(setup(tmp_path), publish_offline_agent_results=True)
    clock = [1_798_000_000, 10**12]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    monkeypatch.setattr(offline_clock, "tick", lambda: clock[1])
    monkeypatch.setattr(offline_target, "check", lambda _: "reachable")
    offline.execute(cfg, "enable")
    return cfg, clock


def complete(cfg):
    key = agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    assert agent.execute(cfg, "run", task_id=key)["state"] == "succeeded"
    return key


def take(cfg):
    return pub.claim(cfg, offline._owner(cfg), uuid4(), threading.Event(), agent=True)


def ack(frame, **changes):
    return p.OfflineAgentAck(
        **(
            dict(
                epoch=frame.epoch,
                request=frame.request,
                task_id=frame.report.task_id,
                status="stored",
            )
            | changes
        )
    )


def test_agent_flags_are_strict_and_do_not_follow_report_consent(tmp_path):
    c = Settings(
        connector={"publish_offline_results": True, "accept_offline_results": True}
    ).connector
    relay = enrolled(tmp_path, relay=True).settings.connector.mesh
    for name in ("publish_offline_agent_results", "accept_offline_agent_results"):
        assert getattr(c, name) is False
        for bad in (1, "yes", None):
            with pytest.raises(ValueError):
                Settings(connector={name: bad})
        with pytest.raises(ValueError, match="relay_only"):
            Settings(connector={"mesh": relay, name: True})
    with pytest.raises(ValueError, match="tls_cert"):
        Settings(connector={"enabled": True, "accept_offline_agent_results": True})


def test_only_selected_settled_check_and_exact_ack(local, monkeypatch):
    cfg, clock = local
    job = agent.execute(cfg, "prepare", alias=ALIAS)["task_id"]
    with pytest.raises(ValueError):
        pub.delivery(cfg, "publish", job, agent=True)
    calls = []

    def during(target):
        calls.append(1)
        assert agent.execute(cfg, "show", task_id=job)["state"] == "unknown"
        with pytest.raises(ValueError):
            pub.delivery(cfg, "publish", job, agent=True)
        return "reachable"

    monkeypatch.setattr(offline_target, "check", during)
    agent.execute(cfg, "run", task_id=job)
    assert take(cfg) is None
    with pytest.raises(ValueError):
        pub.delivery(cfg, "publish", job)
    disabled = configure(cfg, publish_offline_agent_results=False, publish_offline_results=True)
    with pytest.raises(ValueError):
        pub.delivery(disabled, "publish", job, agent=True)
    cfg = configure(cfg, publish_offline_agent_results=True)
    owner = offline._owner(cfg)
    picked = pub.delivery(cfg, "publish", job, agent=True, ttl=40)
    assert picked["delivery"] == "queued" and picked["until"] == clock[0] + 40
    assert pub.claim(cfg, owner, uuid4(), threading.Event()) is None
    assert pub.delivery(cfg, "publish", job, agent=True, ttl=400) == picked
    first = take(cfg)
    assert isinstance(first, p.OfflineAgentReport)
    assert first.report.result.endpoint == "reachable"
    assert all(
        t not in p.encode_frame(first)
        for t in (BACKEND, PIN, TOKEN, "profile", "alias", "127.0.0.1", "home", "lab")
    )
    wrong = p.OfflineAck(**ack(first).model_dump(exclude={"type"}))
    assert not pub.acknowledge(cfg, owner, wrong)
    clock[0] += 16
    cfg = load_config(cfg.config_path, cfg.env_file)
    second = take(cfg)
    assert second.report == first.report and second.request != first.request
    for stale in (ack(first), ack(second, epoch=first.epoch), ack(second, request=first.request)):
        assert not pub.acknowledge(cfg, owner, stale)
    assert pub.acknowledge(cfg, owner, ack(second))
    assert pub.delivery(cfg, "delivery", job, agent=True)["delivery"] == "delivered"
    assert take(cfg) is None and calls == [1]


@pytest.mark.parametrize(
    "event",
    ["disable", "stop", "expiry", "elapsed", "reset", "rotation", "removed", "changed-config"],
)
def test_revoking_check_publication_and_reopening_do_not_replay(local, event, tmp_path):
    cfg, clock = local
    key = complete(cfg)
    pub.delivery(cfg, "publish", key, agent=True, ttl=20)
    first = take(cfg)
    owner = offline._owner(cfg)
    clock[0] += 16
    if event == "disable":
        offline.execute(cfg, "disable")
        offline.execute(cfg, "enable")
    elif event == "stop":
        pub.delivery(cfg, "stop-delivery", key, agent=True)
    elif event == "expiry":
        clock[0] += 4
    elif event == "elapsed":
        clock[1] += 20 * offline_clock.NS
    elif event == "reset":
        clock[1] -= 1
    else:
        if event == "rotation":
            (tmp_path / "computer.key").write_text("acpc_" + "A" * 43, encoding="ascii")
        elif event == "removed":
            configure(cfg, offline_agent_checks=[])
        else:
            configure(cfg, publish_offline_agent_results=False)
        with pytest.raises(ValueError):
            pub.claim(cfg, owner, uuid4(), threading.Event(), agent=True)
        return
    assert take(cfg) is None
    assert not pub.acknowledge(cfg, owner, ack(first))
    assert pub.delivery(cfg, "delivery", key, agent=True)["delivery"] in {
        "stopped_unconfirmed",
        "expired_unconfirmed",
    }


def test_purge_and_grant_cleanup_are_independent(local):
    cfg, clock = local
    key = complete(cfg)
    pub.delivery(cfg, "publish", key, agent=True)
    clock[0] += 86401
    offline.execute(cfg, "status")
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        assert not db.execute("SELECT id FROM offline_agent_publication").fetchall()


@pytest.mark.parametrize("withdraw", ["sender", "profile"])
def test_observed_opt_out_cannot_revive_old_selections(local, withdraw):
    cfg, clock = local
    keys = [complete(cfg) for _ in range(2)]
    for key in keys:
        pub.delivery(cfg, "publish", key, agent=True)
    in_flight = take(cfg)
    # Both the unsent and possibly delivered copies must be retired on sight.
    if withdraw == "sender":
        configure(cfg, publish_offline_agent_results=False)
    else:
        configure(cfg, offline_agent_checks=[])
    with pytest.raises(ValueError):
        take(cfg)
    cfg = configure(cfg, publish_offline_agent_results=True, offline_agent_checks=[ALIAS])
    clock[0] += 16
    assert take(cfg) is None
    assert not pub.acknowledge(cfg, offline._owner(cfg), ack(in_flight))
    assert {pub.delivery(cfg, "delivery", key, agent=True)["delivery"] for key in keys} == {
        "stopped",
        "stopped_unconfirmed",
    }


def test_cross_kind_id_selection_never_replaces_counts(local, tmp_path, monkeypatch):
    from uuid import UUID

    from fakes.offline import report

    cfg, _ = local
    cfg = configure(cfg, publish_offline_results=True)
    report(tmp_path)
    key = offline.execute(cfg, "prepare")["task_id"]
    offline.execute(cfg, "run", task_id=key)
    pub.delivery(cfg, "publish", key)
    monkeypatch.setattr(agent, "uuid4", lambda: UUID(hex=key))
    assert complete(cfg) == key
    with pytest.raises(ValueError, match="another outcome"):
        pub.delivery(cfg, "publish", key, agent=True)
    assert take(cfg) is None
    frame = pub.claim(cfg, offline._owner(cfg), uuid4(), threading.Event())
    assert frame.report.action == "test-report" and frame.report.task_id == key


async def test_two_channels_share_one_slot_and_never_accept_a_cross_kind_ack(local, tmp_path):
    import asyncio

    from acp_gateway.connectors import offline_upload
    from acp_gateway.connectors.launch import ConnectorLaunch
    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.relay import RelayPeer
    from fakes.offline import report

    cfg, _ = local
    cfg = configure(cfg, publish_offline_results=True)
    job = complete(cfg)
    pub.delivery(cfg, "publish", job, agent=True)
    report(tmp_path)
    counts = offline.execute(cfg, "prepare")["task_id"]
    offline.execute(cfg, "run", task_id=counts)
    pub.delivery(cfg, "publish", counts)
    launch = ConnectorLaunch.from_saved(cfg)
    publisher = offline_upload.OfflinePublisher(cfg, launch, TOKEN, ConnectorMaintenance([], {}))
    args = (launch.hello(cfg), launch.dispatcher_url, TOKEN, launch.tls_fingerprint)
    session = publisher.bind(*args, reports=True, checks=True)
    peer = RelayPeer(None, uuid4(), ["lab"], offline_uploader=session)
    for expected, key, ok, bad in (
        (p.OfflineReport, counts, p.OfflineAck, p.OfflineAgentAck),
        (p.OfflineAgentReport, job, p.OfflineAgentAck, p.OfflineAck),
    ):
        task = asyncio.create_task(session.poll(peer))
        try:
            payload, _, _, sent, _ = await asyncio.wait_for(peer.outbox.get(), 15)
            frame = p.decode_frame(payload)
            assert isinstance(frame, expected) and frame.report.task_id == key
            sent.set_result(None)
            assert not await session.poll(peer) and peer.outbox.empty()
            fields = dict(epoch=frame.epoch, request=frame.request, task_id=key, status="stored")
            session.receive(bad(**fields))
            await asyncio.sleep(0)
            assert not task.done()
            session.receive(ok(**fields))
            assert await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert pub.delivery(cfg, "delivery", counts)["delivery"] == "delivered"
    assert pub.delivery(cfg, "delivery", job, agent=True)["delivery"] == "delivered"
    with pytest.raises(p.ProtocolError):
        publisher.bind(*args, reports=True, checks=False).receive(ack(frame))
    with pytest.raises(p.ProtocolError):
        publisher.bind(*args, reports=False, checks=False)


def test_late_withdrawal_between_commit_and_submit_is_durable(local, monkeypatch):
    from acp_gateway.connectors import offline_storage

    cfg, _ = local
    job = complete(cfg)
    pub.delivery(cfg, "publish", job, agent=True)
    original = offline_storage._Journal.commit
    changed = []

    def on_commit(db):
        original(db)
        if (
            not changed
            and db.execute("SELECT state FROM offline_agent_publication").fetchone()[0]
            == "unconfirmed"
        ):
            changed.append(1)
            configure(cfg, publish_offline_agent_results=False)

    monkeypatch.setattr(offline_storage._Journal, "commit", on_commit)
    with pytest.raises(ValueError):
        pub.claim(
            cfg,
            offline._owner(cfg),
            uuid4(),
            threading.Event(),
            agent=True,
            submit=lambda *_: pytest.fail("submitted"),
        )
    cfg = configure(cfg, publish_offline_agent_results=True)
    assert changed == [1]
    assert pub.delivery(cfg, "delivery", job, agent=True)["delivery"] == "stopped_unconfirmed"


@pytest.mark.parametrize("route", ["disabled-config", "connector-off", "connector-removed"])
def test_restart_remembers_removed_permission_without_connecting(local, monkeypatch, route):
    from acp_gateway.cli.main import main
    from acp_gateway.connectors.launch import ConnectorLaunch

    cfg, _ = local
    job = complete(cfg)
    pub.delivery(cfg, "publish", job, agent=True)
    if route == "connector-removed":
        disabled = configure(cfg, offline_agent_checks=[])
    else:
        disabled = configure(cfg, publish_offline_agent_results=False)
    if route == "disabled-config":
        assert take(disabled) is None
    else:
        launch = ConnectorLaunch.from_saved(disabled)
        called = []

        async def pretend(*args, **kwargs):
            called.append("no-network")
            assert ("offline_publisher" in kwargs) == (route == "connector-removed")

        monkeypatch.setattr("acp_gateway.connectors.commands.run_connector", pretend)
        monkeypatch.setattr(
            "acp_gateway.update_bootstrap.ensure_updates",
            lambda *a, **kw: pytest.fail("unexpected updater"),
        )
        assert (
            main(
                [
                    "--config",
                    str(disabled.config_path),
                    "--env-file",
                    str(disabled.env_file),
                    "connector",
                    "--dispatcher-url",
                    launch.dispatcher_url,
                    "--computer-id",
                    launch.computer_id,
                    "--token-file",
                    str(launch.token_file),
                ]
            )
            == 0
        )
        assert called == ["no-network"]
    cfg = configure(cfg, publish_offline_agent_results=True, offline_agent_checks=[ALIAS])
    assert take(cfg) is None
    assert pub.delivery(cfg, "delivery", job, agent=True)["delivery"] == "stopped"


def test_reconcile_without_prior_queue_does_not_upgrade_old_local_journal(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from integration.test_offline_clock_migration import legacy

    cfg, file = legacy(tmp_path, monkeypatch, extras=True)
    pub.reconcile_check_consent(cfg, offline._owner(cfg))
    with closing(sqlite3.connect(file)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute(
            "SELECT count(*) FROM offline_agent_checks WHERE state='prepared'"
        ).fetchone() == (1,)


def test_explain_delivery_reads_one_local_observation_without_contact(local, monkeypatch, capsys):
    import socket

    from acp_gateway.cli.main import main

    cfg, _ = local
    key = complete(cfg)
    args = [
        "--config",
        str(cfg.config_path),
        "--env-file",
        str(cfg.env_file),
        "offline",
        "agent",
        "delivery",
        key,
        "--explain",
    ]

    def stop(*_a, **_kw):
        pytest.fail("diagnosis cannot contact peers or run a check")

    monkeypatch.setattr(offline_target, "check", stop)
    monkeypatch.setattr(socket.socket, "connect", stop)
    monkeypatch.setattr(socket.socket, "sendto", stop)
    monkeypatch.setattr(socket, "getaddrinfo", stop)

    def state():
        assert main([*args, "--json"]) == 0
        text = capsys.readouterr().out
        for word in (TOKEN, PIN, BACKEND, f'"{ALIAS}"', "wss://"):
            assert word not in text
        return json.loads(text)["observations"][0]

    check = state()
    assert check["delivery"] == "not_published" and take(cfg) is None
    assert check["execution"] == "succeeded" and check["endpoint"] == "reachable"
    assert check["model_access"] == "disabled" and check["model_availability"] == "unverified"
    assert check["device"]["status"] == "unknown"
    pub.delivery(cfg, "publish", key, agent=True)
    assert state()["delivery"] == "queued"
    assert take(cfg)
    assert state()["delivery"] == "unconfirmed"
    pub.delivery(cfg, "stop-delivery", key, agent=True)
    assert state()["delivery"] == "stopped_unconfirmed"
    assert main([*args, "--lang", "ru"]) == 0
    out = capsys.readouterr().out
    assert "тот же ID" in out and "Доставка" in out and "не проверялась" in out
