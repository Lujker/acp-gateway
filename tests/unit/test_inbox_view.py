"""Terminal output remains readable and inert across widths, locales and encodings."""

import json
from types import SimpleNamespace

import httpx
import pytest

from acp_gateway.cli.inbox import RequestError, _call, _inbox, _validate
from acp_gateway.cli.inbox_view import InboxView, _width
from acp_gateway.cli.main import _build_parser

ROW = {
    "id": "5678ffafedcc",
    "created_at": "2026-12-28T15:00:00Z",
    "finished_at": None,
    "agent": "desktop/codex",
    "channel": "telegram",
    "status": "completed",
    "delivery": "unknown",
}


@pytest.mark.parametrize("width", [40, 72, 80, 120])
@pytest.mark.parametrize("lang", ["en", "ru"])
def test_complete_id_and_separate_delivery_survive_wrapping(width, lang, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.setenv("NO_COLOR", "1")
    view = InboxView(lang, False)
    row = ROW | {"needs_approval": True, "agent": "漢字" * 50 + "\x1b]8;;\x07"}
    row["approval_windows"] = [
        {"channels": ["cli", "telegram", "web"], "expires_at": "2026-12-28T15:05:10Z"},
        {"channels": [], "expires_at": "2026-12-28T15:05:11Z"},
    ]
    view.page({"tasks": [row], "next_before": row["id"]})
    out = capsys.readouterr().out
    assert "cli, telegram, web" in out and "2026-12-" in out
    assert ("No approvers online" if lang == "en" else "Некому ответить") in out
    assert row["id"] in out and "--before" in out
    assert "approval" in out if lang == "en" else "подтверждения" in out
    assert "unknown" in out if lang == "en" else "неизвестно" in out
    assert "completed" in out if lang == "en" else "готово" in out
    assert "\x1b" not in out and "\x07" not in out
    assert max(map(_width, out.splitlines())) <= width


def test_keep_json_parseable_even_with_redirected_legacy_stream(capsys):
    record = {"id": "demo", "status": "completed", "prompt": "Пример", "answer": "日本\x1b"}
    InboxView("en", True).result(record)
    text = capsys.readouterr().out
    assert text.isascii() and "\x1b" not in text and json.loads(text) == record


@pytest.mark.parametrize(
    "arguments",
    [["job", "--limit", "3"], ["job", "--nodes"], ["--limit", "0"], ["--nodes", "--agent", "a"]],
)
def test_conflicting_arguments_cannot_select_a_broader_view(arguments):
    args = _build_parser().parse_args(["inbox", *arguments])
    with pytest.raises(ValueError):
        _validate(args)


def test_failed_calls_never_reflect_server_text_or_follow_redirects():
    def reply(request):
        return httpx.Response(307, headers={"location": "/health"}, json={"detail": "hidden"})

    with httpx.Client(transport=httpx.MockTransport(reply), base_url="http://127.0.0.1") as c:
        with pytest.raises(RequestError) as error:
            _call(c, "GET", "/api/v1/tasks")
        assert "hidden" not in str(error.value) and "307" in str(error.value)


def test_changed_page_resets_cursor_and_denied_result_is_not_replayed(capsys, monkeypatch):
    keys = iter(["n", "1", "", "q"])
    monkeypatch.setattr("builtins.input", lambda label: next(keys))
    requests = []

    def remote(request):
        requests.append(request)
        if "before" in request.url.params:
            return httpx.Response(404)
        if request.url.path.endswith("/result"):
            return httpx.Response(403)
        return httpx.Response(200, json={"tasks": [ROW], "next_before": ROW["id"]})

    args = SimpleNamespace(
        nodes=False,
        watch=False,
        delivery=None,
        attention=None,
        interactive=True,
        channel="cli",
        agent=None,
        computer=None,
        status=None,
        job_id=None,
        limit=1,
        before=None,
    )
    with httpx.Client(transport=httpx.MockTransport(remote), base_url="http://127.0.0.1") as c:
        _inbox(c, args, InboxView("en", False))
    output = capsys.readouterr().out
    assert "List changed" in output and "only read the list" in output
    assert len(requests) == 4 and all(r.method == "GET" for r in requests)
    assert requests[0].url == requests[2].url


def test_watch_filters_and_emits_only_changed_pages_as_json_lines(capsys):
    from acp_gateway.cli.inbox import _watch

    page = {"tasks": [ROW], "next_before": None}
    changed = {"tasks": [ROW | {"delivery": "delivered"}], "next_before": None}
    pages = iter([page, page, changed])
    traffic = []

    def remote(req):
        traffic.append(req.url.path)
        assert req.method == "GET"
        if req.url.path == "/api/v1/events":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream; charset=utf-8"},
                content=b'event: refresh\ndata: {"reason":"snapshot"}\n\n: keepalive\n\n'
                b'event: private\ndata: {"path":"/health"}\n\n'
                b'event: refresh\ndata: {"reason":"changed"}\n\n'
                b'event: refresh\ndata: {"reason":"changed"}\n\n',
            )
        assert req.url.params["channel"] == "telegram"
        return httpx.Response(200, json=next(pages))

    with (
        httpx.Client(transport=httpx.MockTransport(remote), base_url="http://127.0.0.1") as c,
        pytest.raises(ValueError, match="stream ended"),
    ):
        _watch(c, {"channel": "telegram"}, InboxView("en", True))
    assert [json.loads(row) for row in capsys.readouterr().out.splitlines()] == [page, changed]
    assert traffic == ["/api/v1/events"] + ["/api/v1/tasks"] * 3


@pytest.mark.parametrize("status", [401, 403, 429])
def test_watch_exits_on_lost_grant_and_does_not_repeat_requests(status, capsys):
    from acp_gateway.cli.inbox import _watch

    calls = []

    def remote(req):
        calls.append(req.url.path)
        return httpx.Response(status, content=b"private")

    with (
        httpx.Client(transport=httpx.MockTransport(remote), base_url="http://127.0.0.1") as c,
        pytest.raises(RequestError) as err,
    ):
        _watch(c, {}, InboxView("en", False))
    assert err.value.status == status
    assert calls == ["/api/v1/events"]
    assert not capsys.readouterr().out


@pytest.mark.parametrize("args", [["--before", "job1"], ["--nodes"], ["-i"], ["job1"]])
def test_watch_is_limited_to_the_first_page(args):
    opts = _build_parser().parse_args(["inbox", "--watch", *args])
    with pytest.raises(ValueError):
        _validate(opts)


@pytest.mark.parametrize("language", ["ru", "en"])
def test_terminal_route_shapes_do_not_leak_or_reorder(language, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "110")
    monkeypatch.setenv("NO_COLOR", "1")
    view = InboxView(language, False)
    data = {"id": "pc", "name": "Рабочий", "status": "online", "agents": ["echo"], "aliases": []}
    link = {
        "via": ["office", "edge"],
        "latency_ms": 42,
        "unavailable": 2,
        "recovering": False,
        "since": "2026-12-28T15:00:00Z",
    }
    view.nodes({"nodes": [dict(data, link=link)]})
    txt = capsys.readouterr().out
    assert "edge → office → pc" in txt and "42" in txt
    view.nodes({"nodes": [dict(data, role="relay", agents=[])]})
    role = capsys.readouterr().out.lower()
    assert ("посредник" if language == "ru" else "relay only") in role
    view.nodes(
        {
            "nodes": [
                dict(
                    data,
                    status="offline",
                    link=dict(link, via=[None], latency_ms=None, recovering=True),
                )
            ]
        }
    )
    txt = capsys.readouterr().out
    assert "None" not in txt
    assert "повтор" in txt if language == "ru" else "resend" in txt
    view.nodes({"nodes": [dict(data, link=dict(link, via=["\x1b]8;;\x07"]))]})
    assert "\x1b" not in capsys.readouterr().out


def test_timeline_localized_unknown_delivery_and_hidden_terminal_actions(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    InboxView("ru", False).timeline(
        {
            "id": "job",
            "truncated": True,
            "events": [
                {"source": "relay", "kind": "relay_queued", "hops": 0, "at": ROW["created_at"]},
                {"source": "relay", "kind": "relay_resumed", "hops": 2, "at": ROW["created_at"]},
                {"source": "future", "kind": "\x1b[2Jnew\u202e", "at": None},
                {"source": "delivery", "kind": "delivery_unknown", "at": None},
            ],
        }
    )
    out = capsys.readouterr().out
    assert "не подтверждена" in out and "напрямую" in out and "2" in out
    assert "время неизвестно" in out and "не повторяйте" in out.lower()
    assert "\x1b" not in out and "\u202e" not in out
    assert max(map(_width, out.splitlines())) <= 40


@pytest.mark.parametrize("language", ["ru", "en"])
def test_mesh_hints_separate_anonymous_transport_from_registration_and_expiry(language, capsys):
    now = "2026-12-29T04:12:00Z"
    link = {
        "via": [],
        "since": now,
        "recovering": False,
        "last_overflow_at": now,
        "order_reason": "faster",
        "health": {
            "reported_at": now,
            "stale": True,
            "active": 2,
            "capacity": 2,
            "certificate": now,
            "busy_at": now,
            "refused_at": now,
            "neighbors": [{"node": "mini", "certificate": now}],
            "probes": [
                {
                    "via": ["mini"],
                    "result": code,
                    "elapsed_ms": 19,
                    "checked_at": now,
                    "hop": 1 if code == "relay-busy" else None,
                    "stale": True,
                }
                for code in ("relay-busy", "auth-required", "relay-denied", "exit-down")
            ],
        },
    }
    node = {"id": "work", "name": "Work", "status": "offline", "agents": [], "link": link}
    view = InboxView(language, False)
    view.nodes({"nodes": [node]})
    text = capsys.readouterr().out.lower()
    for word in (
        ["устарел", "переполн", "занят", "без входа", "довер", "выход", "сертификат"]
        if language == "ru"
        else ["stale", "overflow", "busy", "no login", "trust", "exit", "certificate"]
    ):
        assert word in text
    assert "2/2" in text and "19" in text and "mini" in text
    assert ("задержк" if language == "ru" else "latency") in text
    link.pop("health")
    view.nodes({"nodes": [node]})
    assert ("нет отчёта" if language == "ru" else "no report") in capsys.readouterr().out.lower()
