"""CLI to real owner and client endpoints. No network listener or external services."""

import asyncio
import json
import os
import secrets
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.cli.main import main
from acp_gateway.core import GatewayCore
from acp_gateway.storage import Conversation, JobStatus, Store


@pytest.fixture
async def terminal(tmp_path, monkeypatch):
    if os.name == "posix":
        tmp_path.chmod(0o700)
    config, env = tmp_path / "config.yaml", tmp_path / "local.env"
    config.write_text("gateway: {port: 9001}\n", encoding="utf-8")
    secret = secrets.token_urlsafe(24)
    env.write_text("ACPGW_API_TOKEN=" + secret, encoding="utf-8")
    monkeypatch.delenv("ACPGW_API_TOKEN", raising=False)
    store = Store.open(":memory:")
    core = GatewayCore(store, {})
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(core, cli, SecretStr(secret))
    loop = asyncio.get_running_loop()
    sync_client = httpx.Client
    calls = []

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app)) as transport,
    ):
        for job, channel, agent in (
            ("job_1", "cli", "home/codex"),
            ("job_2", "mcp", "work/fox"),
            ("job_3", "cli", "home2/codex"),
        ):
            s = store.add_session(
                Conversation(channel, "thread", agent), f"native-{job}", str(tmp_path)
            )
            store.add_job(job, s.id, prompt="Saved question")
            if job != "job_3":
                store.finish_job(job, JobStatus.COMPLETED, answer="Saved answer \x1b[2J \u202e")

        def send(request):
            assert request.url.host == "127.0.0.1" and request.url.port == 9001
            url = request.url.path
            calls.append((request.method, url))
            if url.startswith("/api/v1/"):
                assert request.method == "GET"
                assert request.headers["authorization"].startswith("Bearer acpgw_d1_")
            else:
                assert url.startswith("/client-sessions")
                assert request.headers["authorization"] == "Bearer " + secret
            coro = transport.request(
                request.method, str(request.url), headers=request.headers, content=request.read()
            )
            response = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=10)
            return httpx.Response(response.status_code, content=response.content)

        def make_client(**kwargs):
            assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
            return sync_client(transport=httpx.MockTransport(send), **kwargs)

        monkeypatch.setattr(httpx, "Client", make_client)

        async def run(*params):
            prefix = ["--config", str(config), "--env-file", str(env)]
            return await asyncio.to_thread(main, [*prefix, *params])

        yield SimpleNamespace(
            run=run,
            sessions=app.state.client_devices,
            calls=calls,
            file=str(tmp_path / "app.json"),
            app=app,
        )
    store.close()


async def test_owner_gets_filtered_pages_and_saved_answer_with_no_session_left(terminal, capsys):
    t = terminal
    assert await t.run("inbox", "--attention", "--delivery", "unknown", "--json") == 0
    assert json.loads(capsys.readouterr().out)["tasks"] == []
    assert await t.run("inbox", "--limit", "1", "--json") == 0
    page = json.loads(capsys.readouterr().out)
    assert page["tasks"][0]["id"] == "job_3" and page["next_before"] == "job_3"
    assert not t.sessions.list_active()
    assert await t.run("inbox", "--before", "job_3", "--json") == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)["tasks"]] == ["job_2", "job_1"]
    assert await t.run("inbox", "--computer", "home", "--status", "completed") == 0
    out = capsys.readouterr().out
    assert "job_1" in out and "job_2" not in out and "job_3" not in out
    assert await t.run("inbox", "job_1") == 0
    out = capsys.readouterr().out
    assert "Saved answer" in out and "Saved question" in out
    assert "\x1b" not in out and "\u202e" not in out
    assert await t.run("inbox", "job_3") == 1
    assert "409" in capsys.readouterr().err
    assert not t.sessions.list_active()


async def test_file_only_client_skips_owner_config_and_cannot_expand_permissions(
    terminal, monkeypatch, capsys
):
    t = terminal
    assert await t.run("devices", "issue", "Reader", "--out", t.file, "--json") == 0
    captured = capsys.readouterr()
    assert "acpgw_d1_" not in captured.out + captured.err
    d = json.loads(captured.out)
    assert d["name"] == "Reader" and d["permissions"] == [] and d["channels"] == ["cli"]
    assert await t.run("devices", "list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"devices": [d]}
    with monkeypatch.context() as m:
        m.setattr("acp_gateway.config.load_config", lambda *_: pytest.fail("read owner secrets"))
        assert await t.run("inbox", "--device-file", t.file, "--computer", "home", "--json") == 0
        assert [r["id"] for r in json.loads(capsys.readouterr().out)["tasks"]] == ["job_1"]
        assert await t.run("inbox", "--device-file", t.file, "job_1") == 1
        assert "403" in capsys.readouterr().err
    assert await t.run("devices", "revoke", d["id"]) == 0
    assert await t.run("inbox", "--device-file", t.file, "--json") == 1
    assert "401" in capsys.readouterr().err and not t.sessions.list_active()


async def test_issued_device_scoped_by_source_computer_and_explicit_rights(terminal, capsys):
    t = terminal
    assert (
        await t.run(
            "devices",
            "issue",
            "Panel",
            "--out",
            t.file,
            "--channel",
            "mcp",
            "--computer",
            "work",
            "--ttl-minutes",
            "2",
            "--results",
            "--nodes",
        )
        == 0
    )
    assert "acpgw_d1_" not in capsys.readouterr().out
    args = ["inbox", "--device-file", t.file, "--json"]
    assert await t.run(*args, "job_2") == 0
    assert json.loads(capsys.readouterr().out)["answer"].startswith("Saved answer")
    assert await t.run(*args, "job_1") == 1
    assert "404" in capsys.readouterr().err
    assert await t.run(*args, "--nodes") == 0
    assert json.loads(capsys.readouterr().out) == {"nodes": []}
    assert await t.run(*args, "--computer", "home") == 0
    assert json.loads(capsys.readouterr().out)["tasks"] == []


async def test_no_overwrite_no_leaked_grant_and_no_path_injection(terminal, capsys):
    t = terminal
    assert await t.run("devices", "issue", "One", "--out", t.file) == 0
    registered = t.sessions.list_active()
    assert await t.run("devices", "issue", "Two", "--out", t.file) == 1
    assert t.sessions.list_active() == registered
    captured = capsys.readouterr()
    assert "acpgw_d1_" not in captured.out + captured.err
    t.calls.clear()
    assert await t.run("devices", "revoke", "../health") == 1
    assert await t.run("inbox", "../health") == 1
    assert not t.calls


async def test_interactive_terminal_pages_view_refresh_and_quit(terminal, monkeypatch, capsys):
    t = terminal
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("NO_COLOR", "1")
    answers = iter(["n", "1", "", "p", "r", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    assert await t.run("inbox", "--interactive", "--limit", "1", "--lang", "ru") == 0
    out = capsys.readouterr().out
    assert "Задачи" in out and "job_2" in out and "Saved answer" in out and "\x1b" not in out
    assert ("GET", "/api/v1/tasks/job_2/result") in t.calls
    assert not t.sessions.list_active()


async def test_interactive_attention_running_preview_and_session(terminal, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("NO_COLOR", "1")
    answers = iter(["a", "a", "w", "w", "v", "i", "", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    assert await terminal.run("inbox", "-i", "--lang", "en") == 0
    out = capsys.readouterr().out
    assert "Attention only" in out and "Running only" in out and "Saved question" in out
    assert "No matching tasks" in out and "Expires" in out
    assert terminal.calls.count(("GET", "/api/v1/tasks")) == 6
    assert not terminal.sessions.list_active()


async def test_reader_cannot_enable_previews_without_permission(terminal, monkeypatch, capsys):
    t = terminal
    assert await t.run("devices", "issue", "Viewer", "--out", t.file) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    answers = iter(["v", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    assert await t.run("inbox", "-i", "--device-file", t.file, "--lang", "en") == 0
    out = capsys.readouterr().out
    assert "only read the list" in out and "Saved question" not in out
    assert ("GET", "/api/v1/me") in t.calls


async def test_m_key_scoped_map_and_declined_grant(terminal, monkeypatch, capsys):
    t = terminal
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    answers = iter(["m", "", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    assert await t.run("inbox", "-i", "--lang", "ru") == 0
    assert "Компьютеры" in capsys.readouterr().out
    assert ("GET", "/api/v1/nodes") in t.calls
    assert not t.sessions.list_active()
    assert await t.run("devices", "issue", "Viewer", "--out", t.file) == 0
    t.calls.clear()
    answers = iter(["m", "q"])
    assert await t.run("inbox", "-i", "--device-file", t.file, "--lang", "ru") == 0
    assert ("GET", "/api/v1/nodes") not in t.calls
    assert "права" in capsys.readouterr().out.lower()


async def test_timeline_works_with_status_only_and_does_not_read_output(
    terminal, monkeypatch, capsys
):
    t = terminal
    assert await t.run("inbox", "--timeline") == 1
    assert "job" in capsys.readouterr().err.lower()
    assert await t.run("devices", "issue", "Reader", "--out", t.file, "--json") == 0
    capsys.readouterr()
    assert await t.run("inbox", "job_1", "--timeline", "--device-file", t.file, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert [event["kind"] for event in data["events"]] == [
        "accepted",
        "turn_completed",
        "result_saved",
    ]
    assert "Saved answer" not in repr(data)
    assert await t.run("inbox", "job_2", "--timeline", "--device-file", t.file) == 1
    assert "404" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    answers = iter(["t 1", "", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(answers))
    assert (
        await t.run("inbox", "-i", "--device-file", t.file, "--computer", "home", "--lang", "ru")
        == 0
    )
    out = capsys.readouterr().out
    assert "История задания" in out and "Ответ сохранён" in out
    assert all(not path.endswith("/result") for _, path in t.calls)


async def test_explain_uses_one_metadata_request_no_result_and_no_grant_expansion(
    terminal, monkeypatch, capsys
):
    t = terminal
    assert await t.run("inbox", "job_1", "--explain", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["version"] == 1
    assert data["observations"][0]["execution"] == "completed"
    assert "Saved" not in repr(data) and "codex" not in repr(data)
    assert t.calls[1] == ("GET", "/api/v1/tasks/job_1") and len(t.calls) == 3
    assert not t.sessions.list_active()
    assert await t.run("devices", "issue", "Reader", "--computer", "home", "--out", t.file) == 0
    capsys.readouterr()
    monkeypatch.setattr("acp_gateway.config.load_config", lambda *_: pytest.fail("owner config"))
    args = ("inbox", "--device-file", t.file, "--explain")
    t.calls.clear()
    assert await t.run(*args, "job_1", "--lang", "ru") == 0
    text = capsys.readouterr().out
    assert "Выполнение" in text and "job_1" in text and "Saved" not in text
    assert await t.run(*args, "--channel", "cli", "--json") == 0
    page = json.loads(capsys.readouterr().out)
    assert [item["task_id"] for item in page["observations"]] == ["job_1"]
    assert await t.run(*args, "job_3") == 1 and "404" in capsys.readouterr().err
    assert await t.run(*args, "--nodes") == 1 and "403" in capsys.readouterr().err
    assert t.calls == [
        ("GET", "/api/v1/tasks/job_1"),
        ("GET", "/api/v1/tasks"),
        ("GET", "/api/v1/tasks/job_3"),
        ("GET", "/api/v1/nodes"),
    ]


async def test_explain_page_and_empty_inventory_are_bounded(terminal, capsys):
    t = terminal
    assert await t.run("inbox", "--explain", "--limit", "1", "--json") == 0
    page = json.loads(capsys.readouterr().out)
    assert page["next_before"] == "job_3" and len(page["observations"]) == 1
    assert await t.run("inbox", "--nodes", "--explain", "--json") == 0
    assert json.loads(capsys.readouterr().out)["observations"] == []
    assert not t.sessions.list_active()
    t.calls.clear()
    for flags in (["--watch"], ["-i"], ["job_1", "--timeline"]):
        assert await t.run("inbox", "--explain", *flags) == 1
        assert "--explain" in capsys.readouterr().err
    assert not t.calls


async def test_explain_preserves_node_scope_and_masks_foreign_path(terminal, capsys):
    t = terminal
    home = dict(
        computer_id="home",
        display_name="Private name",
        enabled=True,
        connected=True,
        advertised_agents=["other_agent"],
        route=dict(via=["hidden"], unavailable=0, order_reason="faster"),
    )
    t.app.state.dispatcher = SimpleNamespace(
        status=lambda: [home, {**home, "computer_id": "hidden", "route": None}]
    )
    assert (
        await t.run("devices", "issue", "Reader", "--computer", "home", "--nodes", "--out", t.file)
        == 0
    )
    capsys.readouterr()
    t.calls.clear()
    assert await t.run("inbox", "--nodes", "--explain", "--device-file", t.file, "--json") == 0
    raw = capsys.readouterr().out
    assert t.calls == [("GET", "/api/v1/nodes")]
    for field in ("hidden", "Private name", "other_agent", "faster"):
        assert field not in raw
    (item,) = json.loads(raw)["observations"]
    assert item["computer"] == "home" and item["path"]["kind"] == "relay"


async def test_explain_transport_failure_has_no_diagnosis_or_local_fallback(
    terminal, monkeypatch, capsys
):
    t = terminal
    assert await t.run("devices", "issue", "Reader", "--out", t.file) == 0
    capsys.readouterr()

    def lost(*a, **k):
        raise httpx.ConnectError("private address")

    monkeypatch.setattr("acp_gateway.cli.inbox._connect", lost)
    assert await t.run("inbox", "--explain", "--device-file", t.file) == 1
    streams = capsys.readouterr()
    assert not streams.out and "Cause unknown" in streams.err and "private" not in streams.err


async def test_review_cleanup_failure_keeps_snapshot_and_warns_about_session(
    terminal, monkeypatch, capsys
):
    from acp_gateway.cli import inbox

    t = terminal
    request = inbox._call

    def broken_delete(client, method, path, **kwargs):
        if method == "POST":
            assert kwargs["json"]["permissions"] == [] and kwargs["json"]["ttl_minutes"] == 1
        if method == "DELETE":
            raise httpx.ConnectError("private address")
        return request(client, method, path, **kwargs)

    monkeypatch.setattr(inbox, "_call", broken_delete)
    assert await t.run("inbox", "job_1", "--explain", "--json") == 1
    streams = capsys.readouterr()
    assert json.loads(streams.out)["observations"][0]["task_id"] == "job_1"
    assert len(t.sessions.list_active()) == 1
    assert "temporary" in streams.err and "acpgw devices list" in streams.err
    assert "no snapshot" not in streams.err and "private" not in streams.err
