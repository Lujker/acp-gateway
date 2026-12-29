"""The HTTPS client has its own ASGI boundary, cookie and bounded pairing ceremony."""

from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from acp_gateway.api.app import create_app
from acp_gateway.channels.cli import CliChannel
from acp_gateway.config import Settings, WebSettings
from acp_gateway.core import GatewayCore
from acp_gateway.storage import Conversation, JobStatus, Store

SITE = "https://desk.example.org"
PAIR = "/client-sessions/pair"
POST = {"Origin": SITE, "X-ACP-Client": "1"}
COOKIE = "__Host-acpgw"
CLAIM = "__Host-acpgw-claim"


@pytest.mark.parametrize(
    "origin",
    [
        "http://desk.example.org",
        "https://*",
        "https://127.0.0.1",
        "https://a@desk.example.org",
        SITE + "/sub",
        SITE + "#bad",
        SITE + "?",
        SITE + "/",
        SITE + ":0",
        SITE + ":99999",
        " " + SITE,
        SITE + "\n",
        SITE + "\\evil",
        "https://localhost",
        "https://[::1]",
        "https://desk..org",
    ],
)
def test_web_requires_a_single_exact_https_origin(origin):
    with pytest.raises(ValidationError):
        WebSettings(enabled=True, origin=origin)


def test_web_off_by_default_no_bind_or_port_overlap():
    assert not Settings().web.enabled
    assert WebSettings(enabled=True, origin="https://Desk.example.org:443").origin == SITE
    assert WebSettings(enabled=True, origin=SITE + ":9443").port == 8767
    for extra in (
        {},
        {"origin": SITE, "host": "192.0.2.1"},
        {"origin": SITE, "port": 8765},
        {"origin": SITE, "port": 8766},
    ):
        with pytest.raises(ValidationError):
            Settings(web={"enabled": True, **extra})


@pytest.fixture
async def web():
    store = Store.open(":memory:")
    core = GatewayCore(store, {}, computer_aliases={"home.example.org": "home"})
    cli = CliChannel()
    core.add_channel(cli)
    app = create_app(
        core, cli, SecretStr("admin-fixture"), web=WebSettings(enabled=True, origin=SITE)
    )
    for channel, computer in (("web", "home"), ("cli", "work")):
        row = store.add_session(
            Conversation(channel, "fixture", computer + "/codex"), "native-" + computer, "/test"
        )
        store.add_job(computer, row.id, prompt="never submitted")
        store.finish_job(computer, JobStatus.COMPLETED, answer="only a fixture")
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer admin-fixture"},
        ) as owner,
        httpx.AsyncClient(transport=httpx.ASGITransport(app.state.web_app), base_url=SITE) as phone,
        httpx.AsyncClient(transport=httpx.ASGITransport(app.state.web_app), base_url=SITE) as other,
    ):
        yield SimpleNamespace(owner=owner, phone=phone, other=other, app=app, core=core)
    app.state.client_devices.close()
    store.close()


async def invite(web, **kwargs):
    response = await web.owner.post(PAIR, json={"name": "My Phone", "channels": ["web"], **kwargs})
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["url"].startswith(SITE + "/#pair=") and data["expires_in"] == 120
    return data["id"], data["url"].split("#pair=")[1]


async def claim(web, secret):
    response = await web.phone.post("/pair/claim", headers=POST, json={"ticket": secret})
    assert response.status_code == 200 and secret not in response.text
    assert len(response.json()["code"]) == 6
    assert web.phone.cookies.get(CLAIM) and not web.phone.cookies.get(COOKIE)
    return response.json()["code"]


async def confirm(web, pair_id, code):
    return await web.owner.post(f"{PAIR}/{pair_id}/confirm", json={"code": code})


async def finish(web):
    return await web.phone.post("/pair/finish", headers=POST, json={})


async def paired(web, **kwargs):
    pair_id, ticket = await invite(web, **kwargs)
    code = await claim(web, ticket)
    approved = await confirm(web, pair_id, code)
    assert approved.status_code == 200
    assert (await finish(web)).status_code == 200
    return approved.json()


async def test_two_party_confirmation_one_use_and_revoke(web):
    pair_id, ticket = await invite(web, computer="home.example.org", permissions=["results"])
    code = await claim(web, ticket)
    proof = web.phone.cookies.get(CLAIM)
    assert (
        await web.other.post("/pair/claim", headers=POST, json={"ticket": ticket})
    ).status_code == 404
    assert (await finish(web)).status_code == 202
    assert (await web.phone.get("/api/v1/tasks")).status_code == 401
    approved = await confirm(web, pair_id, code)
    assert approved.status_code == 200 and "token" not in approved.text
    assert (await confirm(web, pair_id, code)).status_code == 404
    assert (await web.other.post("/pair/finish", headers=POST, json={})).status_code == 401
    response = await finish(web)
    cookie = web.phone.cookies.get(COOKIE)
    assert cookie and not web.phone.cookies.get(CLAIM) and cookie != proof
    assert cookie not in response.text and response.status_code == 200
    value = next(v for v in response.headers.get_list("set-cookie") if v.startswith(COOKIE + "="))
    for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert flag in value
    assert "Domain=" not in value
    denied = await web.other.post(
        "/pair/finish", headers={**POST, "Cookie": CLAIM + "=" + proof}, json={}
    )
    assert denied.status_code == 401
    me = await web.phone.get("/api/v1/me")
    assert me.json() == approved.json() and me.json()["computer"] == "home"
    assert cookie not in (await web.owner.get("/client-sessions")).text
    page = (await web.phone.get("/api/v1/tasks")).json()
    assert [row["id"] for row in page["tasks"]] == ["home"]
    assert (await web.phone.get("/api/v1/tasks/home/result")).json()["answer"] == "only a fixture"
    assert (await web.phone.get("/api/v1/tasks/work/result")).status_code == 404
    assert (await web.phone.get("/api/v1/nodes")).status_code == 403
    assert (
        await web.owner.get("/api/v1/me", headers={"Authorization": "Bearer " + cookie})
    ).status_code == 401
    assert (await web.owner.delete("/client-sessions/" + me.json()["id"])).status_code == 204
    assert (await web.phone.get("/api/v1/tasks")).status_code == 401


async def test_incorrect_code_burns_pairing_cancellation_and_timeout(web):
    pair_id, ticket = await invite(web)
    code = await claim(web, ticket)
    wrong = "123456" if code != "123456" else "654321"
    assert (await confirm(web, pair_id, wrong)).status_code == 403
    assert (await confirm(web, pair_id, code)).status_code == 404
    assert (await finish(web)).status_code == 401
    pair_id, ticket = await invite(web)
    assert (await web.owner.delete(f"{PAIR}/{pair_id}")).status_code == 204
    assert (
        await web.phone.post("/pair/claim", headers=POST, json={"ticket": ticket})
    ).status_code == 404
    pair_id, ticket = await invite(web)
    code = await claim(web, ticket)
    assert (await confirm(web, pair_id, code)).status_code == 200
    devices = web.app.state.client_devices
    now = devices.clock()
    devices.clock = lambda: now + 121
    assert (await finish(web)).status_code == 401
    assert devices.list_active() == []


async def test_pending_budget_cancel_and_device_expiry(web):
    for _ in range(8):
        await invite(web)
    assert (await web.owner.post(PAIR, json={"name": "overflow"})).status_code == 429
    devices = web.app.state.client_devices
    now = devices.clock()
    devices.clock = lambda: now + 121
    await paired(web, ttl_minutes=1)
    assert (await web.phone.get("/api/v1/tasks/home/result")).status_code == 403
    status_only = await web.phone.get("/api/v1/tasks/home/timeline")
    assert status_only.status_code == 200 and "only a fixture" not in status_only.text
    assert "result_saved" in status_only.text
    assert (await web.phone.get("/api/v1/tasks/work/timeline")).status_code == 404
    devices.clock = lambda: now + 181
    assert (await web.phone.get("/api/v1/tasks/home/timeline")).status_code == 401
    assert (await web.phone.get("/api/v1/me")).status_code == 401


async def test_strict_host_origin_framing_body_limits_and_separation(web):
    pair_id, ticket = await invite(web)
    assert (
        await web.owner.post(PAIR, headers={"Origin": SITE}, json={"name": "No"})
    ).status_code == 403
    for headers in (
        {},
        {"Origin": SITE},
        {"X-ACP-Client": "1"},
        {**POST, "Origin": "null"},
        {**POST, "Origin": SITE + ".other"},
        {**POST, "Sec-Fetch-Site": "cross-site"},
        {**POST, "Host": "evil.example.org"},
        {**POST, "Authorization": "Bearer admin-fixture"},
        [*POST.items(), ("Origin", SITE)],
    ):
        denied = await web.phone.post("/pair/claim", headers=headers, json={"ticket": ticket})
        assert denied.status_code in {400, 403}
        assert denied.headers["cache-control"] == "no-store" and ticket not in denied.text
        assert "frame-ancestors 'none'" in denied.headers["content-security-policy"]
        assert "access-control-allow-origin" not in denied.headers
    for path in ("/client-sessions", "/health", "/mcp", "/api/v1/me", "/api/v1/../health"):
        assert (await web.phone.get(path)).status_code in {401, 404}
    assert (await web.phone.post("/pair/claim", headers=POST, content=b"{}")).status_code == 415
    assert (
        await web.phone.post("/pair/claim", headers=POST, json={"ticket": "x" * 10000})
    ).status_code == 413
    assert (
        await web.phone.post("/pair/claim?ticket=" + ticket, headers=POST, json={})
    ).status_code == 400
    assert (
        await web.phone.post("/pair/claim", headers=POST, json={"ticket": "x"})
    ).status_code == 422
    code = await claim(web, ticket)
    assert (await confirm(web, pair_id, code)).status_code == 200
    assert (await finish(web)).status_code == 200
    for path in (
        "/client-sessions",
        "/mcp",
        "/maintenance",
        "/health",
        "/jobs",
        "/api/v1/client-sessions",
    ):
        assert (await web.phone.get(path)).status_code == 404
    for headers in (
        {"Origin": "https://evil.example.org"},
        {"Sec-Fetch-Site": "same-site"},
        {"Host": "localhost"},
        {"Host": "desk.example.org:1234"},
    ):
        assert (await web.phone.get("/api/v1/me", headers=headers)).status_code == 403
    assert (await web.phone.post("/logout")).status_code == 403
    cookie = web.phone.cookies.get(COOKIE)
    assert (await web.phone.post("/logout", headers=POST, json={})).status_code == 204
    assert not web.phone.cookies.get(COOKIE)
    assert (
        await web.other.get("/api/v1/me", headers={"Cookie": COOKIE + "=" + cookie})
    ).status_code == 401
    assert not web.app.state.client_devices.list_active()


async def test_web_listener_is_loopback_only_and_exits_with_owner(web, monkeypatch):
    import asyncio

    from acp_gateway.api.web import _WebServer, listen_web

    device = await paired(web)
    seen = []

    async def serve(self, sockets):
        seen.append(
            (
                sockets[0].getsockname()[0],
                self.config.proxy_headers,
                self.config.access_log,
                self.config.ws,
            )
        )
        self.started = True
        while not self.should_exit:
            await asyncio.sleep(0.002)

    monkeypatch.setattr(_WebServer, "serve", serve)
    async with listen_web(web.app.state.web_app, 0):
        assert seen == [("127.0.0.1", False, False, "none")]
        assert web.app.state.client_devices.list_active()[0].id == device["id"]
    assert not web.app.state.client_devices.list_active()


async def test_browser_is_unavailable_without_explicit_opt_in():
    store = Store.open(":memory:")
    try:
        app = create_app(GatewayCore(store, {}), CliChannel(), SecretStr("fixture"))
        assert app.state.web_app is None
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer fixture"},
        ) as owner:
            assert (await owner.post(PAIR, json={"name": "phone"})).status_code in {404, 405}
            assert (await owner.get("/app.js")).status_code == 404
    finally:
        store.close()


async def test_revoke_during_body_read_and_no_cookie_ambiguity(web):
    device = await paired(web)
    raw = web.phone.cookies.get(COOKIE)
    duplicate = {"Cookie": f"{COOKIE}={raw}; {COOKIE}=bad"}
    assert (await web.other.get("/api/v1/tasks", headers=duplicate)).status_code == 401

    async def revoke():
        yield b"{"
        assert (await web.owner.delete("/client-sessions/" + device["id"])).status_code == 204
        yield b"}"

    response = await web.phone.post(
        "/logout", headers={**POST, "Content-Type": "application/json"}, content=revoke()
    )
    assert response.status_code == 401


async def test_public_webview_shell_is_self_contained_and_never_renders_secrets(web):
    _, ticket = await invite(web)
    document = await web.phone.get("/")
    assert document.status_code == 200 and ticket not in document.text
    assert "ACP Gateway" in document.text and "https://" not in document.text
    assert "unsafe-inline" not in document.headers["content-security-policy"]
    assert "default-src 'none'" in document.headers["content-security-policy"]
    for path, mime in (
        ("/app.css", "text/css"),
        ("/app.js", "text/javascript"),
        ("/mark.svg", "image/svg+xml"),
    ):
        asset = await web.phone.get(path)
        assert asset.status_code == 200 and asset.headers["content-type"].startswith(mime)
        assert asset.headers["cache-control"] == "no-store" and ticket not in asset.text
        if path == "/app.js":
            for bad in (".innerHTML", "eval(", "localStorage", "sessionStorage", "document.cookie"):
                assert bad not in asset.text
            assert "history.replaceState" in asset.text
    for private in ("/index.html", "/web.py", "/static/../web.py", "/app.css.bak"):
        assert (await web.phone.get(private)).status_code in {401, 404}


async def test_short_titles_are_opt_in_and_checked_against_result_scope(web):
    await paired(web, permissions=["results"], channels=["web"])
    client = web.phone
    baseline = (await client.get("/api/v1/tasks")).json()["tasks"]
    assert "never submitted" not in str(baseline)
    url = "/api/v1/tasks?preview=true"
    response = await client.get(url)
    assert response.status_code == 200
    assert [r["preview"] for r in response.json()["tasks"]] == ["never submitted"]
    await client.post("/logout", headers=POST, json={})
    await paired(web)
    assert (await client.get(url)).status_code == 403


async def test_lost_owner_confirmation_cancels_even_after_pickup(web):
    pair_id, ticket = await invite(web)
    code = await claim(web, ticket)
    assert (await confirm(web, pair_id, code)).status_code == 200
    assert (await finish(web)).status_code == 200
    assert (await web.phone.get("/api/v1/me")).status_code == 200
    # The CLI timed out reading the successful response. Cancel the invitation.
    assert (await web.owner.delete(f"{PAIR}/{pair_id}")).status_code == 204
    assert (await web.phone.get("/api/v1/me")).status_code == 401
    assert not web.app.state.client_devices.list_active()
