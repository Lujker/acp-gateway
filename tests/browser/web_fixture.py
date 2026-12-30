"""ASGI over stdio for the optional headless browser check. No listening socket."""

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.config import PolicySettings, WebSettings
from acp_gateway.core import GatewayCore
from acp_gateway.storage import Conversation, JobStatus, Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integration.test_web_actions import PAIR, SITE, EchoAgent

FIXTURES = [
    ("cli", "Итоги проверки на Windows", JobStatus.COMPLETED, "Готово."),
    ("web", "Собери список изменений для следующей версии", JobStatus.INTERRUPTED, None),
    ("mcp", "Сверь доменные адреса коннекторов", JobStatus.FAILED, None),
    ("cli", "Check <img src=x onerror=alert(1)>", JobStatus.COMPLETED, "<script>alert(1)</script>"),
    ("web", "Проверь, какие агенты сейчас доступны", JobStatus.COMPLETED, "Агент Codex доступен."),
    ("cli", "Запусти локальные тесты компонентов", JobStatus.RUNNING, None),
    (
        "web",
        "Что изменилось в проекте за сегодня?",
        JobStatus.COMPLETED,
        "Добавлены вход по QR-коду и разовые решения для запросов агента.\n\n"
        "Что проверить\n\n"
        "1. Сверьте код на телефоне и в терминале.\n"
        "2. Проверьте перечень доступных компьютеров.\n"
        "3. Откройте завершённую задачу и скопируйте ответ.\n\n"
        "Рабочие службы продолжают работать без перезапуска.",
    ),
]


async def serve():
    pipe, sys.stdout = sys.stdout, sys.stderr
    agent = EchoAgent()
    core = GatewayCore(
        Store.open(":memory:"),
        {"home/codex": agent},
        policy=PolicySettings(approver_channels=["web"]),
    )
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(
        core, cli, SecretStr("local-fixture"), web=WebSettings(enabled=True, origin=SITE)
    )
    computer = {
        "computer_id": "home",
        "enabled": True,
        "connected": True,
        "display_name": "Домашний ПК",
        "advertised_agents": ["codex"],
        "route": {"via": ["office", "edge"], "unavailable": 2},
        "connected_at": "2026-12-29T01:28:00+00:00",
        "latency_ms": 34,
    }
    edge = dict(
        computer,
        computer_id="edge",
        display_name="VPS",
        advertised_agents=["hermes"],
        route={"via": [], "unavailable": 0},
        latency_ms=8,
    )
    office = dict(
        computer,
        computer_id="office",
        display_name="Офисный шлюз",
        advertised_agents=["goose"],
        route={"via": ["edge"], "unavailable": 1},
        latency_ms=19,
    )
    laptop = dict(
        computer,
        computer_id="laptop",
        display_name="Ноутбук",
        connected=False,
        disconnected_at="2026-12-29T01:43:00+00:00",
        parked_streams=1,
    )
    legacy = dict(computer, computer_id="older", display_name="Мастерская", route=None)
    disabled = dict(
        computer, computer_id="retired", display_name="Архив", enabled=False, connected=False
    )
    # Only the fleet grant may see these relays and the fallback reason.
    computer["route"]["order_reason"] = "available"
    computer["health"] = {
        "reported_at": "2026-12-29T01:43:00+00:00",
        "stale": False,
        "certificate": "2027-06-30T00:00:00+00:00",
        "neighbors": [],
        "capacity": 0,
        "active": 0,
        "busy_at": None,
        "refused_at": None,
        "probes": [
            {
                "via": via,
                "result": result,
                "elapsed_ms": elapsed,
                "stale": old,
                "checked_at": "2026-12-29T01:20:00+00:00" if old else "2026-12-29T01:42:00+00:00",
                "hop": None,
            }
            for via, result, elapsed, old in (
                ([], "timeout", 2200, False),
                (["office", "edge"], "auth-required", 131, False),
                (["edge"], "probe-unsupported", 1, False),
                (["laptop"], "auth-required", 988, True),
                (["unlisted"], "certificate", 500, False),
            )
        ],
    }
    fleet = [computer, office, edge, laptop, legacy, disabled]
    if os.getenv("ACPGW_FIXTURE_NAMES") == "en":
        names = ("Home PC", "Office gateway", "VPS", "Laptop", "Workshop", "Archive")
        for row, name in zip(fleet, names, strict=True):
            row["display_name"] = name
    app.state.dispatcher = SimpleNamespace(status=lambda: fleet)
    await core.start()
    try:
        for i, (channel, question, status, answer) in enumerate(FIXTURES):
            record = core.store.add_session(
                Conversation(channel, "fixture", "home/codex"), f"sample-{i}", "/example"
            )
            key = f"acp_{1000 + i}"
            core.store.add_job(key, record.id, prompt=question)
            if status.finished:
                core.store.finish_job(key, status, answer=answer or "")
        invitation = device = None
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer local-fixture"},
            ) as admin,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app.state.web_app), base_url=SITE
            ) as client,
        ):
            while raw := await asyncio.to_thread(sys.stdin.readline):
                msg = json.loads(raw)
                if msg["kind"] == "quit":
                    return
                if msg["kind"] == "invite":
                    rights = [] if msg.get("reader") else ["nodes", "results", "control", "approve"]
                    if msg.get("fleet"):
                        rights = ["nodes"]
                    result = await admin.post(
                        PAIR,
                        json={
                            "name": "Test phone",
                            "channels": ["cli", "mcp", "web"],
                            "computer": None if msg.get("fleet") else "home",
                            "permissions": rights,
                        },
                    )
                    result.raise_for_status()
                    invitation = result.json()["id"]
                    data = {"url": result.json()["url"]}
                elif msg["kind"] == "confirm":
                    result = await admin.post(
                        f"{PAIR}/{invitation}/confirm", json={"code": msg["code"]}
                    )
                    result.raise_for_status()
                    device = result.json()["id"]
                    data = {"ok": True}
                elif msg["kind"] == "revoke":
                    result = await admin.delete("/client-sessions/" + device)
                    result.raise_for_status()
                    data = {"ok": True}
                elif msg["kind"] == "long":
                    computer.update(
                        display_name="設定" * 40 + "<img onerror=alert(1)>",
                        route={"via": ["office", "edge", "older"], "unavailable": 6},
                    )
                    office.update(display_name="a" * 85)
                    data = {"ok": True}
                elif msg["kind"] == "restore":
                    laptop.update(
                        connected=True,
                        parked_streams=0,
                        route={"via": [], "unavailable": 0},
                        latency_ms=27,
                        disconnected_at=None,
                    )
                    data = {"ok": True}
                elif msg["kind"] == "count":
                    data = {"prompts": len(agent.sent)}
                else:
                    # Only serve the synthetic HTTPS origin. Never forward cookies from one
                    # browser context to another via the Python client's internal jar.
                    target = urlsplit(msg["url"])
                    if (
                        target.scheme + "://" + target.netloc != SITE
                        or target.path == "/api/v1/events"
                    ):
                        raise ValueError("unexpected fixture URL")
                    client.cookies.clear()
                    response = await client.request(
                        msg["method"],
                        msg["url"],
                        headers=msg["headers"],
                        content=msg.get("body") or b"",
                    )
                    data = {
                        "status": response.status_code,
                        "headers": dict(response.headers),
                        "cookies": response.headers.get_list("set-cookie"),
                        "body": base64.b64encode(response.content).decode(),
                    }
                print(json.dumps(data), file=pipe, flush=True)
    finally:
        await core.close()


if __name__ == "__main__":
    asyncio.run(serve())
