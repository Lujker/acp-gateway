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
    view.page({"tasks": [row], "next_before": row["id"]})
    out = capsys.readouterr().out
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
