"""Only the explicit check command may contact configured ingress names, anonymously."""

import json
import socket
import ssl
from types import SimpleNamespace

import pytest
from websockets.exceptions import InvalidStatus

from acp_gateway.cli.main import main


def config(tmp_path, text="connector: {enabled: true, public_url: gw.example.org}"):
    file = tmp_path / "config.yaml"
    file.write_text(text, encoding="utf-8")
    return ["--config", str(file), "addresses", "--json"]


@pytest.fixture
def dns(monkeypatch):
    queries = []

    def lookup(host, port, **kwargs):
        queries.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return queries


def test_no_implicit_or_disabled_probe(dns, tmp_path, capsys):
    args = config(tmp_path)
    assert main(args) == 0
    capsys.readouterr()
    assert (
        main(
            [
                *config(tmp_path, "connector: {enabled: false, public_url: gw.example.org}"),
                "--check",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["checks"] == []
    assert not dns


@pytest.mark.parametrize(
    ("code", "state"),
    [(401, "auth-required"), (302, "wrong-response"), (404, "wrong-path"), (503, "unavailable")],
)
def test_anonymous_wss_handshake_never_follows_redirects(
    dns, tmp_path, monkeypatch, capsys, code, state
):
    from acp_gateway.cli import network_check

    async def connect(url, **kwargs):
        assert url == "wss://gw.example.org/connect"
        assert "additional_headers" not in kwargs and kwargs["proxy"] is None
        assert kwargs["ssl"].check_hostname and kwargs["ssl"].verify_mode == ssl.CERT_REQUIRED
        raise InvalidStatus(SimpleNamespace(status_code=code, reason_phrase="NEVER_ECHO"))

    monkeypatch.setattr(network_check, "_NoRedirectConnect", connect)
    assert main([*config(tmp_path), "--check"]) == (0 if code == 401 else 1)
    output = capsys.readouterr().out
    assert "NEVER_ECHO" not in output and "Authorization" not in output
    result = json.loads(output)["checks"][0]
    assert result["dns"] == "ok" and result["tls"] == "ok" and result["result"] == state
    assert dns == [("gw.example.org", 443)]


@pytest.mark.parametrize(
    ("failure", "state"),
    [
        (ssl.SSLCertVerificationError(), "certificate"),
        (TimeoutError(), "timeout"),
        (OSError(), "unreachable"),
    ],
)
def test_safe_connection_errors(dns, tmp_path, monkeypatch, capsys, failure, state):
    from acp_gateway.cli import network_check

    async def connect(*args, **kwargs):
        raise failure

    monkeypatch.setattr(network_check, "_NoRedirectConnect", connect)
    assert main([*config(tmp_path), "--check"]) == 1
    assert json.loads(capsys.readouterr().out)["checks"][0]["result"] == state


def test_dns_failure_prevents_socket(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise socket.gaierror("private path")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    assert main([*config(tmp_path), "--check"]) == 1
    output = capsys.readouterr().out
    assert "private" not in output
    result = json.loads(output)["checks"][0]
    assert result["dns"] == "failed" and result["tls"] == "unchecked"


def test_web_origin_only_matches_our_public_shell(dns, tmp_path, monkeypatch, capsys):
    import httpx

    def reply(request):
        assert str(request.url) == "https://desk.example.org:8443/"
        assert "authorization" not in request.headers and "cookie" not in request.headers
        return httpx.Response(200, headers={"X-ACP-Web": "1", "Content-Type": "text/html"})

    cls = httpx.AsyncClient

    def make_client(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return cls(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    args = config(tmp_path, "web: {enabled: true, origin: 'https://desk.example.org:8443'}")
    assert main([*args, "--check"]) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["result"] == "web-ready"
    assert dns == [("desk.example.org", 8443)]


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (socket.gaierror("hidden"), "dns"),
        (TimeoutError("hidden"), "timeout"),
        (ssl.SSLError("hidden"), "tls"),
        (ssl.SSLCertVerificationError("hidden"), "certificate"),
        (ConnectionRefusedError("hidden"), "unreachable"),
    ],
)
async def test_mesh_pinned_probe_preserves_connection_reason(monkeypatch, failure, expected):
    import asyncio

    from acp_gateway.cli.network_check import probe_route

    async def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(asyncio, "open_connection", fail)
    mesh = SimpleNamespace(url="wss://desk.example.org/connect", routes=())
    assert await probe_route(mesh, 0, "AA" * 32) == (None, expected)
