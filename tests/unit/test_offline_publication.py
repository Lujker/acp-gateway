"""Only an explicit terminal selection may leave the computer on its own binding."""

import json
import threading
from uuid import uuid4

import pytest

from acp_gateway.cli.main import main
from acp_gateway.config import Settings, load_config
from acp_gateway.connectors import offline
from acp_gateway.connectors.offline_storage import journal
from acp_gateway.connectors.protocol import OfflineAck, encode_frame
from fakes.offline import SAMPLE, TOKEN, enrolled, report

START = 1_798_000_000


def configure(cfg, enabled=True):
    path = cfg.config_path
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["connector"] = {"publish_offline_results": enabled}
    path.write_text(json.dumps(raw), encoding="utf-8")
    return load_config(path)


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = configure(enrolled(tmp_path))
    clock = [START]
    monkeypatch.setattr(offline, "now", lambda: clock[0])
    monkeypatch.setattr("acp_gateway.connectors.offline_clock._elapsed_ns", lambda: 10**12)
    offline.execute(cfg, "enable", ttl=3600)
    report(tmp_path)
    return cfg, clock


def finished(cfg):
    key = offline.execute(cfg, "prepare")["task_id"]
    assert offline.execute(cfg, "run", task_id=key)["result"] == SAMPLE
    return key


def reply(frame, status="stored", **changes):
    return OfflineAck(
        **(
            dict(
                epoch=frame.epoch,
                request=frame.request,
                task_id=frame.report.task_id,
                status=status,
            )
            | changes
        )
    )


def take(cfg, *, owner=None, event=None):
    from acp_gateway.connectors.offline_publication import claim

    return claim(cfg, owner or offline._owner(cfg), uuid4(), event or threading.Event())


def test_settings_are_strict_and_relay_cannot_publish(tmp_path):
    cfg = enrolled(tmp_path, relay=True)
    for field in ("publish_offline_results", "accept_offline_results"):
        assert getattr(cfg.settings.connector, field) is False
        for bad in (1, "yes", None):
            with pytest.raises(ValueError):
                Settings.model_validate({"connector": {field: bad}})
        raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
        raw["connector"][field] = True
        with pytest.raises(ValueError, match="relay_only"):
            Settings.model_validate(raw)


def test_select_terminal_only_and_never_reread_or_extend(local, tmp_path, monkeypatch):
    from acp_gateway.connectors.offline_publication import delivery

    cfg, clock = local
    key = offline.execute(cfg, "prepare")["task_id"]
    with pytest.raises(ValueError):
        delivery(cfg, "publish", key)
    offline.execute(cfg, "run", task_id=key)
    for ttl in (True, 0, 86401, -1, "5"):
        with pytest.raises(ValueError):
            delivery(cfg, "publish", key, ttl=ttl)
    assert delivery(cfg, "delivery", key)["delivery"] == "not_published"
    assert take(cfg) is None
    disabled = configure(cfg, False)
    with pytest.raises(ValueError):
        delivery(disabled, "publish", key)
    cfg = configure(cfg)
    out = delivery(cfg, "publish", key, ttl=99)
    assert out == {"computer": "home", "task_id": key, "until": START + 99, "delivery": "queued"}
    clock[0] += 10
    assert delivery(cfg, "publish", key, ttl=3600) == out
    assert delivery(cfg, "delivery", key) == out
    report(tmp_path, b"CHANGED")
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("re-read"))
    frame = take(cfg)
    assert frame.report.result.model_dump() == SAMPLE
    assert frame.until == out["until"]
    assert delivery(cfg, "delivery", key)["delivery"] == "unconfirmed"
    assert take(cfg) is None
    assert all(
        term not in encode_frame(frame)
        for term in (
            "home",
            TOKEN,
            "CHANGED",
            "owner",
            "test-report.json",
            "credential",
            "desk.example.org",
        )
    )


def test_reopen_after_drop_old_ack_and_wrong_key_never_close_new_attempt(local):
    from acp_gateway.connectors.offline_publication import acknowledge, delivery

    cfg, clock = local
    key = finished(cfg)
    owner = offline._owner(cfg)
    assert delivery(cfg, "publish", key)["until"] == START + 900
    first = take(cfg)
    clock[0] += 31
    cfg = load_config(cfg.config_path)
    second = take(cfg)
    assert first.request != second.request and first.epoch != second.epoch
    assert first.report == second.report
    for ack in (
        reply(first),
        reply(second, request=uuid4()),
        reply(second, epoch=uuid4()),
        reply(second, task_id="c" * 32),
    ):
        assert not acknowledge(cfg, owner, ack)
    assert not acknowledge(cfg, ("other", b"X" * 32), reply(second))
    assert delivery(cfg, "delivery", key)["delivery"] == "unconfirmed"
    assert acknowledge(cfg, owner, reply(second))
    assert not acknowledge(cfg, owner, reply(second, "conflict"))
    assert delivery(cfg, "delivery", key)["delivery"] == "delivered"
    clock[0] += 40
    assert take(cfg) is None
    assert delivery(cfg, "publish", key)["delivery"] == "delivered"
    assert delivery(cfg, "stop-delivery", key)["delivery"] == "delivered"


def test_revoke_stop_and_expiry_are_final_even_after_fast_reenable(local):
    from acp_gateway.connectors.offline_publication import acknowledge, delivery

    cfg, clock = local
    owner = offline._owner(cfg)
    jobs = [finished(cfg) for _ in range(5)]
    for key in jobs:
        assert delivery(cfg, "publish", key, ttl=86400)["until"] == START + 3600
    assert delivery(cfg, "stop-delivery", jobs[-1])["delivery"] == "stopped"
    first = take(cfg)
    assert delivery(cfg, "stop-delivery", first.report.task_id)["delivery"] == "stopped_unconfirmed"
    assert not acknowledge(cfg, owner, reply(first))
    second = take(cfg)
    offline.execute(cfg, "disable")
    offline.execute(cfg, "enable")
    assert not acknowledge(cfg, owner, reply(second))
    assert take(cfg) is None
    assert all(delivery(cfg, "publish", key)["delivery"].startswith("stopped") for key in jobs)
    key = finished(cfg)
    delivery(cfg, "publish", key, ttl=2)
    third = take(cfg)
    clock[0] += 2
    assert take(cfg) is None
    assert delivery(cfg, "delivery", key)["delivery"] == "expired_unconfirmed"
    assert not acknowledge(cfg, owner, reply(third))
    clock[0] -= 1
    with pytest.raises(ValueError):
        delivery(cfg, "delivery", key)
    clock[0] = START + 86400
    offline.execute(cfg, "status")
    with journal(cfg.settings.resolved_data_dir()) as (db, _):
        assert not db.execute("SELECT * FROM offline_publication").fetchall()


def test_retry_no_starvation_and_conflict_is_terminal(local):
    from acp_gateway.connectors.offline_publication import acknowledge, delivery

    cfg, clock = local
    owner = offline._owner(cfg)
    first, second = finished(cfg), finished(cfg)
    for key in (first, second):
        delivery(cfg, "publish", key)
    one = take(cfg)
    assert acknowledge(cfg, owner, reply(one, "retry"))
    two = take(cfg)
    assert {one.report.task_id, two.report.task_id} == {first, second}
    assert acknowledge(cfg, owner, reply(two, "conflict"))
    assert delivery(cfg, "delivery", two.report.task_id)["delivery"] == "conflict"
    clock[0] += 31
    again = take(cfg)
    assert again.report == one.report
    assert acknowledge(cfg, owner, reply(again, "expired"))
    assert delivery(cfg, "delivery", again.report.task_id)["delivery"] == "expired_unconfirmed"
    assert take(cfg) is None


def test_recheck_binding_config_and_stop_after_reservation(local, tmp_path, monkeypatch):
    from acp_gateway.connectors import offline_storage
    from acp_gateway.connectors.offline_publication import delivery

    cfg, _ = local
    owner = offline._owner(cfg)
    key = finished(cfg)
    delivery(cfg, "publish", key)
    configure(cfg, False)
    with pytest.raises(ValueError):
        take(cfg, owner=owner)
    configure(cfg)
    (tmp_path / "computer.key").write_text("acpc_" + "A" * 43, encoding="ascii")
    with pytest.raises(ValueError):
        take(cfg, owner=owner)
    (tmp_path / "computer.key").write_text(TOKEN, encoding="ascii")
    assert delivery(cfg, "delivery", key)["delivery"] == "queued"
    event = threading.Event()
    real = offline_storage._Journal.commit

    def after(db):
        real(db)
        if db.execute("SELECT state FROM offline_publication").fetchone()[0] == "unconfirmed":
            event.set()

    monkeypatch.setattr(offline_storage._Journal, "commit", after)
    with pytest.raises(ValueError):
        take(cfg, event=event)
    assert event.is_set()
    assert delivery(cfg, "delivery", key)["delivery"] == "unconfirmed"


def test_publishing_requires_encrypted_endpoint(local, tmp_path):
    from acp_gateway.connectors.offline_publication import delivery

    cfg, _ = local
    offline.execute(cfg, "disable")
    path = tmp_path / "setup.json"
    previous = json.loads(path.read_text(encoding="utf-8"))
    previous["connection"]["dispatcher_url"] = "ws://127.0.0.1:8766/connect"
    path.write_text(json.dumps(previous), encoding="utf-8")
    offline.execute(cfg, "enable")
    key = finished(cfg)
    with pytest.raises(ValueError, match="wss"):
        delivery(cfg, "publish", key)
    assert take(cfg) is None


def test_local_status_cli_never_prints_counts_ids_of_other_tasks_or_key(local, capsys):
    cfg, clock = local
    first, second = finished(cfg), finished(cfg)
    args = ["--config", str(cfg.config_path), "offline"]
    assert main([*args, "publish", first, "--ttl", "1", "--json"]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out)["delivery"] == "queued"
    assert all(v not in out for v in ("result", "passed", second, TOKEN))
    assert main([*args, "delivery", first]) == 0
    assert "queued" in capsys.readouterr().out
    clock[0] += 1
    assert main([*args, "stop-delivery", first, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["delivery"] == "expired"
    assert main([*args, "publish", "../bad"]) == 1
    assert "bad" not in capsys.readouterr().err


def test_report_that_expires_between_reservation_and_read_is_publishable(local, monkeypatch):
    from acp_gateway.connectors.offline_publication import delivery

    cfg, clock = local
    job = offline.execute(cfg, "prepare", ttl=2)["task_id"]
    times = iter([START, START + 7])
    clock[0] += 9
    monkeypatch.setattr(offline, "now", lambda: next(times, clock[0]))
    monkeypatch.setattr(offline, "read_report", lambda *_: pytest.fail("too late"))
    result = offline.execute(cfg, "run", task_id=job)
    assert result["state"] == "expired" and result["updated_at"] > result["expires_at"]
    assert delivery(cfg, "publish", job)["delivery"] == "queued"
    frame = take(cfg)
    assert frame.report.state == "expired" and frame.report.result is None
    assert frame.report.updated_at == result["updated_at"]


def test_local_status_never_replaces_already_admitted_output(local):
    from acp_gateway.connectors.offline_publication import claim, delivery
    from acp_gateway.connectors.offline_storage import JournalBusy

    cfg, _ = local
    key = finished(cfg)
    delivery(cfg, "publish", key)
    sent = []

    def submit(frame, budget):
        assert budget.live()
        with pytest.raises(JournalBusy):
            delivery(cfg, "stop-delivery", key)
        sent.append(frame)

    frame = claim(cfg, offline._owner(cfg), uuid4(), threading.Event(), submit=submit)
    assert sent == [frame]
    assert delivery(cfg, "stop-delivery", key)["delivery"] == "stopped_unconfirmed"


@pytest.mark.parametrize("previous", ["queued", "unconfirmed"])
async def test_busy_during_handoff_restores_previous_state_and_retry_budget(
    local, previous, monkeypatch
):
    import asyncio

    from acp_gateway.connectors.maintenance import ConnectorMaintenance
    from acp_gateway.connectors.offline_publication import delivery
    from acp_gateway.connectors.offline_upload import OfflinePublisher
    from acp_gateway.connectors.relay import RelayPeer

    cfg, clock = local
    key = finished(cfg)
    delivery(cfg, "publish", key, ttl=10 if previous == "queued" else 60)
    if previous == "unconfirmed":
        assert take(cfg)
        clock[0] += 20
    launch = offline.ConnectorLaunch.from_saved(cfg)
    publisher = OfflinePublisher(cfg, launch, TOKEN, ConnectorMaintenance([], {}))
    session = publisher.bind(launch.hello(cfg), launch.dispatcher_url, TOKEN, None)
    peer = RelayPeer(None, uuid4(), ["test"])
    prior_submit = session._submit

    async def fill():
        peer.outbox.put_nowait(1)

    def busy(loop, *args):
        asyncio.run_coroutine_threadsafe(fill(), loop).result(timeout=3)
        return prior_submit(loop, *args)

    monkeypatch.setattr(session, "_submit", busy)
    assert not await session.poll(peer)
    assert peer.outbox.get_nowait() == 1 and peer.outbox.empty()
    assert delivery(cfg, "delivery", key)["delivery"] == previous
    clock[0] += 1
    assert take(cfg) is not None


def test_explain_delivery_distinguishes_cancel_before_admission_from_an_attempt(local, capsys):
    cfg, _ = local
    key = offline.execute(cfg, "prepare")["task_id"]
    opts = ["--config", str(cfg.config_path), "offline", "delivery", key, "--explain", "--json"]
    offline.execute(cfg, "cancel", task_id=key)
    assert main(opts) == 0
    item = json.loads(capsys.readouterr().out)["observations"][0]
    assert item["execution"] == "cancelled" and item["delivery"] == "not_published"
    opts[4] = finished(cfg)
    assert main(opts) == 0
    row = json.loads(capsys.readouterr().out)["observations"][0]
    assert row["execution"] == "succeeded" and "passed" not in repr(row)
