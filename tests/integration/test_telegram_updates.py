# ruff: noqa: RUF001
"""Human update inventory through the real Telegram router and panel controls."""

from types import SimpleNamespace

import httpx
import pytest
from packaging.version import Version
from test_telegram import click, feed
from test_telegram import telegram as telegram
from test_telegram_controls import button

from acp_gateway.connectors.protocol import InstallationReport
from acp_gateway.updates import UpdateInventory


def report(manager="docker"):
    return InstallationReport(
        installed_version="0.2.0", manager=manager, source="registry", platform="linux"
    )


async def test_menu_versions_and_explicit_check_are_read_only(telegram):
    _, channel, session, server = telegram
    checks = []
    channel.update_inventory = UpdateInventory(
        package_lookup=lambda version: True,
        local_report=report,
        release_lookup=lambda: checks.append(1) or Version("0.3.0"),
        image_lookup=lambda version: None,
    )
    await feed(channel, 1, "/menu")
    menu = session.sent[-1]
    await click(channel, 2, menu, button(menu, "Обновления").callback_data)
    assert "Диспетчер: 0.2.0" in session.sent[-1].text
    assert "внешний updater" in session.sent[-1].text
    assert "локального включения" not in session.sent[-1].text
    assert "автоматически" in session.sent[-1].text
    assert not checks
    card = session.sent[-1]
    await click(channel, 3, card, button(card, "Проверить версии").callback_data)
    assert "0.3.0" in session.sent[-1].text and checks == [1]
    assert "не опубликован" in session.sent[-1].text
    assert not server.log


@pytest.mark.parametrize("latest,published", [("0.2.0", True), ("0.3.0", False)])
async def test_manual_update_check_explains_pypi_cache_and_updater(telegram, latest, published):
    _, channel, session, _ = telegram
    channel.update_inventory = UpdateInventory(
        local_report=lambda: report("uv"),
        release_lookup=lambda: Version(latest),
        package_lookup=lambda version: published,
    )
    await feed(channel, 1, "/updates_check")
    text = "\n".join(message.text for message in session.sent)
    assert "PyPI" in text and "повторите проверку позже" in text
    assert "Updater недоступен" in text


@pytest.mark.parametrize("case", ["new", "old", "timeout"])
async def test_failed_update_details_respect_capability_and_timeout(telegram, case):
    import asyncio

    from test_telegram import OWNER

    from acp_gateway.connectors.protocol import ComputerDiagnostic, RuntimeResult

    _, channel, session, _ = telegram
    calls = []

    async def runtime(*args, **kwargs):
        calls.append(1)
        if case == "timeout":
            await asyncio.sleep(3)
        return RuntimeResult(
            page=1,
            pages=1,
            profiles=[],
            diagnostics=ComputerDiagnostic(
                version="0.2.8",
                updater="ready",
                maintenance="uncertain",
                running=0,
                requests=0,
                approvals=0,
                opening=0,
                probe="not_run",
            ),
        )

    channel.connector_dispatcher = SimpleNamespace(
        status=lambda: [
            {"computer_id": "work", "connected": True, "runtime_diagnostics": case != "old"}
        ],
        runtime=runtime,
    )
    row = {
        "role": "connector",
        "target": "work",
        "current_version": "0.2.7",
        "version": "0.2.8",
        "status": "failed",
        "id": "abc",
        "reason": "activity_uncertain",
    }
    await channel._update_operation_panel(OWNER, row)
    assert bool(calls) is (case != "old")
    if case == "new":
        assert "Текущее состояние: исход работы неизвестен" in session.sent[-1].text
    else:
        assert "Текущее состояние" not in session.sent[-1].text


async def test_unauthorized_chat_cannot_discover_versions_or_check_releases(telegram):
    _, channel, session, _ = telegram
    channel.update_inventory = UpdateInventory(
        package_lookup=lambda version: True,
        local_report=lambda: pytest.fail("unauthorized discovery"),
        release_lookup=lambda: pytest.fail("unauthorized lookup"),
    )
    await feed(channel, 1, "/updates_check", user=99999)
    assert not session.sent


async def test_release_error_and_old_offline_connectors_have_clear_status(telegram):
    _, channel, session, _ = telegram

    async def remote(target):
        return None

    def lookup():
        raise httpx.ConnectError("private diagnostic")

    dispatcher = SimpleNamespace(
        status=lambda: [
            {"computer_id": "home", "connected": False},
            {"computer_id": "work", "connected": True, "update_inventory": False},
        ],
        update_info=remote,
    )
    channel.update_inventory = UpdateInventory(
        dispatcher, package_lookup=lambda version: True, local_report=report, release_lookup=lookup
    )
    await feed(channel, 1, "/updates_check")
    text = session.sent[-1].text
    assert "не в сети" in text and "старому коннектору" in text
    assert "Не удалось проверить" in text and "private diagnostic" not in text
    await feed(channel, 2, "/updates -1")
    assert "Откройте /updates" in session.sent[-1].text


async def test_confirmed_update_buttons_are_private_and_admit_once(telegram, tmp_path, monkeypatch):
    import time

    from test_telegram import OTHER, OWNER

    from acp_gateway.update_journal import Journal
    from acp_gateway.update_service import LocalUpdates, UpdateService

    _, channel, session, server = telegram
    config = SimpleNamespace(
        settings=SimpleNamespace(
            updates=SimpleNamespace(enabled=True, spool_dir=tmp_path / "spool"),
            resolved_data_dir=lambda: tmp_path,
        )
    )
    local = LocalUpdates(config, role="dispatcher", target="dispatcher")
    monkeypatch.setattr("acp_gateway.update_service.installation_report", lambda **kw: report("uv"))
    spool = Journal(local.path)
    spool.set_worker(
        {"published": time.time(), "role": "dispatcher", "target": "dispatcher", "backend": "uv"}
    )
    journal = Journal(tmp_path / "control.db")
    channel.update_inventory = UpdateInventory(
        package_lookup=lambda version: True,
        local_report=local.report,
        release_lookup=lambda: Version("0.3.0"),
    )
    channel.update_service = UpdateService(channel.update_inventory, journal, local)
    try:
        await feed(channel, 1, "/updates_check")
        card = session.sent[-1]
        await click(channel, 2, card, button(card, "Обновить диспетчер").callback_data)
        confirmation = session.sent[-1]
        confirm = button(confirmation, "Подтвердить").callback_data
        assert "0.2.0 → 0.3.0" in confirmation.text
        assert "продолжение диалога" in confirmation.text
        assert "новая явная команда" in confirmation.text
        assert not spool.unfinished()
        await click(channel, 3, confirmation, confirm, user=OTHER)
        assert not spool.unfinished()
        await click(channel, 4, confirmation, confirm)
        assert len(spool.unfinished()) == 1
        await click(channel, 5, confirmation, confirm)
        assert len(spool.unfinished()) == 1
        row = journal.recent(actor=f"{channel.namespace}:{OWNER}")[0]
        spool.transition(row["id"], ("queued",), "succeeded")
        await feed(channel, 6, f"/update_status {row['id']}")
        assert "Обновление завершено" in session.sent[-1].text
        before = len(session.sent)
        await channel._update_notifications_once()
        await channel._update_notifications_once()
        assert len(session.sent) == before + 1
        assert journal.notice(row["id"], "succeeded") == "delivered"
        reopened = Journal(tmp_path / "control.db")
        assert reopened.notice(row["id"], "succeeded") == "delivered"
        reopened.close()
        await feed(channel, 7, f"/update_status {row['id']}", user=OTHER)
        assert "недоступна вашему чату" in session.sent[-1].text
        assert not server.log
        from aiogram.exceptions import TelegramNetworkError

        failed = journal.create(
            actor=f"{channel.namespace}:{OWNER}",
            role="dispatcher",
            target="dispatcher",
            version="0.4.0",
            current_version="0.3.0",
            binding="local",
            expires=time.time() + 60,
            status="failed",
        )
        session.failures.append(
            lambda method: TelegramNetworkError(method=method, message="ambiguous send")
        )
        with pytest.raises(TelegramNetworkError):
            await channel._update_notifications_once()
        assert journal.notice(failed["id"], "failed") == "unknown"
        before = len(session.sent)
        await channel._update_notifications_once()
        assert len(session.sent) == before
    finally:
        journal.close()
        spool.close()


@pytest.mark.parametrize("enabled", [False, True])
async def test_git_inventory_explains_local_opt_in_and_release_tag(telegram, enabled):
    _, channel, session, server = telegram

    async def remote(target):
        return InstallationReport(
            installed_version="0.2.8",
            manager="unmanaged",
            source="editable",
            platform="win32",
            can_update=enabled,
        )

    channel.update_inventory = UpdateInventory(
        dispatcher=SimpleNamespace(
            status=lambda: [{"computer_id": "home", "connected": True}],
            update_info=remote,
        ),
        local_report=report,
        release_lookup=lambda: Version("0.2.9"),
        package_lookup=lambda version: True,
        image_lookup=lambda version: None,
    )
    await feed(channel, 1, "/updates_check")
    text = session.sent[-1].text
    assert "ПК home: 0.2.8 (Git, Windows)" in text
    assert ("fast-forward до тега версии" in text.casefold()) == enabled
    assert ("--git-checkout" in text) != enabled
    assert not server.log


@pytest.mark.parametrize("healthy", [True, False])
async def test_docker_confirmation_reaches_host_and_reports_checked_outcome(
    telegram, tmp_path, monkeypatch, healthy
):
    """Use real handlers, mailbox, snapshot, Compose argv and recovery with a fake engine."""
    import asyncio
    import json
    import sqlite3
    import time
    from contextlib import closing

    from acp_gateway import remote_update_worker as worker
    from acp_gateway.update_journal import Journal
    from acp_gateway.update_service import LocalUpdates, UpdateService

    _, channel, session, server = telegram
    state, runtime, private = tmp_path / "state", tmp_path / "runtime", tmp_path / "private-updater"
    for folder in (state, runtime, private):
        folder.mkdir(mode=0o700)
    database = state / "gateway.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE gateway_state(data TEXT)")
        conn.execute("INSERT INTO gateway_state VALUES ('original')")
    cfg = SimpleNamespace(
        settings=SimpleNamespace(
            updates=SimpleNamespace(enabled=True, spool_dir=state / "update-spool")
        )
    )
    local = LocalUpdates(cfg, role="dispatcher", target="dispatcher", idle_check=lambda: True)
    image = "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64
    old_image = "sha256:" + "c" * 64
    override = private / "image.json"
    env = tmp_path / ".env"
    env.write_bytes(b"ACPGW_UID=1000\nACPGW_PROXY_NETWORK=private\n")
    policy = {
        "backend": "docker",
        "role": "dispatcher",
        "target": "dispatcher",
        "docker": "fake-engine",
        "service": "gateway",
        "project_dir": str(tmp_path),
        "compose_files": [str(tmp_path / name) for name in ("compose.yaml", "compose.proxy.yaml")],
        "override_file": str(override),
        "image_env": str(env),
        "delivery": "official",
        "auto_refresh": True,
        "images": {},
        "config": "/config/gateway.yaml",
        "env_file": "/config/gateway.env",
        "database": str(database),
        "work_dir": str(private / "backups"),
        "spool_dir": str(local.path.parent),
        "container_spool": "/data/update-spool",
    }
    from fake_update_engine import FakeUpdateEngine

    engine = FakeUpdateEngine(policy)
    starts, pulls = [], []

    def invoke(cmd, **kwargs):
        assert cmd[0] == "fake-engine"
        response = engine(cmd, **kwargs)
        if "maintenance" in cmd:
            return response
        if "compose" in cmd:
            assert all(file in cmd for file in policy["compose_files"])
        if "pull" in cmd:
            pulls.append(cmd[-1])
        elif "{{.Image}}" in cmd:
            return response
        elif "{{json .Mounts}}" in cmd:
            return json.dumps(
                [
                    {"Type": "bind", "Source": str(state), "Destination": "/data", "RW": True},
                    {"Type": "bind", "Source": str(runtime), "Destination": "/config", "RW": False},
                ]
            )
        elif "config" in cmd:
            return json.dumps(
                {
                    "services": {
                        "gateway": {
                            "image": json.loads(override.read_text())["services"]["gateway"][
                                "image"
                            ]
                            if override.exists()
                            else old_image,
                            "volumes": [
                                {"type": "bind", "source": str(state), "target": "/data"},
                                {
                                    "type": "bind",
                                    "source": str(runtime),
                                    "target": "/config",
                                    "read_only": True,
                                },
                            ],
                        }
                    }
                }
            )
        elif "up" in cmd:
            assert {"--wait", "--no-deps", "--no-build", "--pull", "never"} <= set(cmd)
            starts.append(json.loads(override.read_text())["services"]["gateway"]["image"])
            if len(starts) == 1:
                with closing(sqlite3.connect(database)) as conn, conn:
                    conn.execute("UPDATE gateway_state SET data='migrated'")
        elif "version" in cmd:
            return json.dumps({"version": "0.3.0" if len(starts) == 1 else "0.2.0"})
        elif "status" in cmd and len(starts) == 1 and not healthy:
            raise ValueError("unhealthy")
        else:
            assert "down" not in cmd and "--remove-orphans" not in cmd
        return response

    monkeypatch.setattr(worker, "invoke", invoke)
    monkeypatch.setattr(worker, "official_image", lambda version: image)
    monkeypatch.setattr("acp_gateway.update_service.official_image", lambda version: image)
    monkeypatch.setattr("acp_gateway.update_service.installation_report", lambda **kw: report())
    with (
        closing(Journal(local.path)) as spool,
        closing(Journal(tmp_path / "control.db")) as journal,
    ):
        spool.set_worker(
            {
                "published": time.time(),
                "role": "dispatcher",
                "target": "dispatcher",
                "backend": "docker",
                "delivery": "official",
                "versions": [],
            }
        )
        channel.update_inventory = UpdateInventory(
            local_report=local.report,
            release_lookup=lambda: Version("0.3.0"),
            image_lookup=local.version_allowed,
        )
        channel.update_service = UpdateService(channel.update_inventory, journal, local)
        await feed(channel, 1, "/updates_check")
        panel = session.sent[-1]
        await click(channel, 2, panel, button(panel, "Обновить диспетчер").callback_data)
        card = session.sent[-1]
        confirm = button(card, "Подтвердить").callback_data
        assert not spool.unfinished()
        await click(channel, 3, card, confirm)
        await click(channel, 4, card, confirm)
        [row] = spool.unfinished()
        assert spool.transition(row["id"], ("queued",), "running")
        outcome = await asyncio.to_thread(worker.execute, policy, spool.get(row["id"]))
        assert spool.transition(row["id"], ("running",), *outcome)
        await feed(channel, 5, f"/update_status {row['id']}")
        expected = (
            "Обновление завершено" if healthy else "Восстановлены предыдущий образ и база данных"
        )
        assert expected in session.sent[-1].text
        await click(channel, 6, card, confirm)
        assert not spool.unfinished() and len(spool.recent()) == 1
        assert len(journal.recent()) == 1 and not server.log
    assert pulls == [image]
    assert starts == ([image] if healthy else [image, old_image])
    assert (private / "backups" / (row["id"] + ".db")).is_file()
    assert env.read_text().splitlines() == [
        "ACPGW_UID=1000",
        "ACPGW_PROXY_NETWORK=private",
        "ACPGW_IMAGE=" + starts[-1],
    ]
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT data FROM gateway_state").fetchone()[0] == (
            "migrated" if healthy else "original"
        )


async def test_update_pages_only_offer_visible_computers_and_preserve_navigation(telegram):
    from test_telegram import OWNER

    _, channel, session, server = telegram
    identifiers = [f"office_{i:02}_" + "x" * 54 for i in range(11)]

    async def remote(target):
        return InstallationReport(
            installed_version="0.2.8",
            manager="unmanaged",
            source="editable",
            platform="win32",
            can_update=True,
        )

    checks = []
    channel.update_service = SimpleNamespace()
    channel.update_inventory = UpdateInventory(
        dispatcher=SimpleNamespace(
            status=lambda: [{"computer_id": cid, "connected": True} for cid in identifiers],
            update_info=remote,
        ),
        local_report=report,
        release_lookup=lambda: checks.append(1) or Version("0.2.9"),
        package_lookup=lambda version: True,
        image_lookup=lambda version: None,
    )
    await feed(channel, 1, "/updates_check")
    panels = []
    for number in range(2, 20):
        assert len(session.sent) == 1
        card = session.sent[0]
        panels.append(card.text)
        assert "0.2.9" in card.text and "/context" in card.text
        buttons = [b for row in card.reply_markup.inline_keyboard for b in row]
        actions = [
            channel._panels.actions[b.callback_data.removeprefix("u:")].command
            for b in buttons
            if b.callback_data.removeprefix("u:") in channel._panels.actions
        ]
        for cid in identifiers:
            assert (f"/update_prepare connector {cid}" in actions) == (cid in card.text)
        more = [item for item in buttons if "Далее" in item.text]
        if not more:
            break
        channel._recent.clear()  # Simulate reading between pages.
        await click(channel, number, card, more[0].callback_data, user=OWNER)
    assert 2 < len(panels) < 18
    assert all("\n".join(panels).count(cid) == 1 for cid in identifiers)
    await click(channel, 25, card, button(card, "Назад").callback_data)
    assert session.sent[0].text == panels[-2]
    assert checks == [1] and not server.log


async def test_update_check_failure_never_offers_last_known_target_as_fresh(telegram):
    _, channel, session, server = telegram

    def lookup():
        raise httpx.ConnectError("private diagnostic")

    channel.update_service = SimpleNamespace()
    inventory = UpdateInventory(
        local_report=lambda: report("uv").model_copy(update={"can_update": True}),
        release_lookup=lookup,
        package_lookup=lambda version: True,
    )
    channel.update_inventory = inventory
    inventory.latest = "0.3.0"
    await feed(channel, 1, "/updates_check")
    card = session.sent[-1]
    assert "Не удалось проверить" in card.text and "private diagnostic" not in card.text
    assert "предыдущ" in card.text.casefold()
    assert not any(
        "Обновить диспетчер" in b.text for row in card.reply_markup.inline_keyboard for b in row
    )
    assert not server.log


async def test_dispatcher_confirmation_distinguishes_the_server_from_a_pc(telegram):
    from test_telegram import OWNER

    _, channel, session, server = telegram
    await channel._update_operation_panel(
        OWNER,
        {
            "id": "test",
            "role": "dispatcher",
            "target": "dispatcher",
            "current_version": "0.2.8",
            "version": "0.2.9",
            "status": "awaiting_confirmation",
            "reason": None,
        },
    )
    text = session.sent[-1].text
    assert "Подтвердите обновление диспетчера" in text
    assert "этого компьютера" not in text and "attachment" not in text
    assert "0.2.8 → 0.2.9" in text
    assert not server.log


async def test_history_identifies_the_target_result_and_version_even_for_similar_names(telegram):
    from test_telegram import OWNER

    _, channel, session, server = telegram
    prefix = "remote_" + "x" * 52
    targets = [prefix + "home", prefix + "work"]
    history = [
        {"role": "dispatcher", "target": "dispatcher", "status": "succeeded", "id": "a" * 32},
        {"role": "connector", "target": targets[0], "status": "failed", "id": "b" * 32},
        {"role": "connector", "target": targets[1], "status": "unknown", "id": "c" * 32},
    ]

    def recent(*, actor):
        assert actor == f"{channel.namespace}:{OWNER}"
        return [dict(row, version="0.2.9") for row in history]

    channel.update_service = SimpleNamespace(journal=SimpleNamespace(recent=recent))
    await feed(channel, 1, "/update_history")
    message = session.sent[-1]
    labels = [row[0].text for row in message.reply_markup.inline_keyboard[:3]]
    assert "Диспетчер" in labels[0] and "✅" in labels[0]
    assert "home" in labels[1] and "❌" in labels[1]
    assert "work" in labels[2] and "❔" in labels[2]
    assert all("0.2.9" in item and len(item) <= 60 for item in labels)
    assert not server.log
