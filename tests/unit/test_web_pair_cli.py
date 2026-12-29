"""No ticket in redirected output. No controls in untrusted terminal text."""

import json
import sys

import httpx
import pytest

from acp_gateway.cli.inbox import _devices
from acp_gateway.cli.inbox_view import InboxView
from acp_gateway.cli.main import _build_parser
from acp_gateway.config import GatewaySettings

BASE = "https://desk.example.org/#pair="
KEY = "a" * 24
URL = BASE + "X" * 43


@pytest.fixture
def local(monkeypatch):
    seen = []

    def reply(request):
        seen.append((request.method, request.url.path))
        if request.method == "DELETE":
            return httpx.Response(204)
        body = json.loads(request.content)
        if request.url.path.endswith("/confirm"):
            assert body == {"code": "012345"}
            return httpx.Response(
                200,
                json={
                    "id": KEY,
                    "name": "Phone",
                    "permissions": ["results"],
                    "computer": None,
                    "channels": ["web"],
                    "expires_at": "2026-12-29T04:00:00Z",
                },
            )
        assert body["permissions"] == ["results"] and body["channels"] == ["web"]
        return httpx.Response(201, json={"url": URL, "id": KEY, "expires_in": 120})

    monkeypatch.setattr("builtins.input", lambda prompt: "012345")
    with httpx.Client(transport=httpx.MockTransport(reply), base_url="http://127.0.0.1") as owner:

        def run(*extra):
            args = _build_parser().parse_args(["devices", "pair", "Phone", "--results", *extra])
            return _devices(owner, GatewaySettings(), args, InboxView("en", False))

        yield run, seen


def test_private_terminal_invite(local, capsys, monkeypatch):
    run, seen = local
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    run()
    output = capsys.readouterr().out
    assert URL not in output and "012345" not in output and "Phone" in output
    assert len(output.splitlines()) > 18 and "█" in output
    assert seen == [
        ("POST", "/client-sessions/pair"),
        ("POST", f"/client-sessions/pair/{KEY}/confirm"),
    ]


def test_link_explicit_and_abort(local, monkeypatch, capsys):
    run, seen = local
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    with pytest.raises(ValueError):
        run("--link")
    assert seen[-1] == ("DELETE", f"/client-sessions/pair/{KEY}")
    assert URL in capsys.readouterr().out


def test_handoff_requires_explicit_review_and_grant(local, monkeypatch):
    run, seen = local
    with pytest.raises(ValueError, match="--approve"):
        run("--handoff", "--control", "--computer", "home")
    assert not seen
    grants = []
    monkeypatch.setattr("acp_gateway.cli.inbox._pair", lambda *args: grants.append(args[-1]))
    run("--handoff", "--control", "--approve", "--computer", "home")
    assert grants[0]["permissions"] == ["results", "control", "approve", "handoff"]


def test_pair_rejects_redirect(local, monkeypatch):
    run, seen = local
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    with pytest.raises(ValueError, match="terminal"):
        run()
    assert not seen


def test_uncertain_confirmation_warns_owner(local, monkeypatch, capsys):
    run, _ = local
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def interrupted(client, method, path, **kwargs):
        if path == "/client-sessions/pair":
            return {"id": KEY, "url": URL}
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr("acp_gateway.cli.inbox._call", interrupted)
    with pytest.raises(httpx.ReadTimeout):
        run()
    output = capsys.readouterr().out
    assert "devices list" in output and "revoke" in output and URL not in output
