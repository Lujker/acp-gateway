"""Opt-in checks of the owner's configured public entry points. Never enroll or send a Hello."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from time import monotonic
from urllib.parse import urlsplit

import httpx
from websockets.exceptions import InvalidHandshake

from acp_gateway.agents.transport import _NoRedirectConnect
from acp_gateway.cli.console import print_line
from acp_gateway.connectors.mesh_probes import measure_route, wss_check
from acp_gateway.connectors.mesh_probes import probe_route as probe_route

_RESULTS = {
    "probe-unsupported": "Check relay versions. Only explicit probes can discover LAN peers.",
    "auth-required": "The WSS endpoint requested authentication. No computer login was attempted.",
    "web-ready": "The personal WebView responded.",
    "dns": "Check the DNS record for this hostname.",
    "certificate": "Check the certificate chain, expiry, hostname and system clock.",
    "tls": "Check TLS termination and the external port.",
    "wrong-path": "Check the path and proxy mapping.",
    "wrong-response": "Check the selected origin, path and reverse proxy. Redirects are disabled.",
    "unexpected-accept": "The endpoint accepted an anonymous upgrade. Check the access policy.",
    "unavailable": "The upstream is unavailable. Check the dispatcher and proxy.",
    "timeout": "Connection timed out. Check reachability and proxy timeouts.",
    "relay-denied": "Neighbor authentication or path rejected. Check certificates and full paths.",
    "relay-busy": "Relay busy. Wait for capacity or check planned maintenance.",
    "exit-down": "The last relay cannot reach the dispatcher. Check its upstream address.",
    "peer-down": "A neighbor cannot be reached. Check the listener and DNS on that segment.",
    "relay-down": "A relay is unavailable, busy or unable to reach the next hop.",
    "unreachable": "Check the network and configured listener.",
}


async def _web(url):
    async with (
        httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=5) as client,
        client.stream("GET", url + "/") as response,
    ):
        ok = (
            response.status_code == 200
            and response.headers.get("x-acp-web") == "1"
            and response.headers.get("content-type", "").split(";")[0] == "text/html"
        )
        return response.status_code, "web-ready" if ok else "wrong-response"


async def _check(url):
    parts = urlsplit(url)
    started = monotonic()
    report = {"url": url, "dns": "unchecked", "tls": "unchecked", "result": "unreachable"}
    try:
        async with asyncio.timeout(9):
            await asyncio.to_thread(
                socket.getaddrinfo, parts.hostname, parts.port or 443, type=socket.SOCK_STREAM
            )
            report["dns"] = "ok"
            status, result = await (
                wss_check(url, connect=_NoRedirectConnect) if parts.scheme == "wss" else _web(url)
            )
            report["tls"] = "ok"
            report["status"] = status
            report["result"] = (
                "wrong-path" if status == 404 else "unavailable" if status >= 500 else result
            )
    except socket.gaierror:
        report.update(dns="failed", result="dns")
    except (TimeoutError, httpx.TimeoutException):
        report["result"] = "timeout"
    except InvalidHandshake:
        report["result"] = "wrong-response"
    except (OSError, httpx.HTTPError) as exc:
        cause = exc
        while cause.__cause__ is not None and not isinstance(cause, ssl.SSLError):
            cause = cause.__cause__
        if isinstance(cause, ssl.SSLError):
            reason = "certificate" if isinstance(cause, ssl.SSLCertVerificationError) else "tls"
            report.update(tls="failed", result=reason)
    report["elapsed_ms"] = round((monotonic() - started) * 1000)
    return report


async def _checks(settings):
    checks = []
    if settings.connector.enabled and settings.connector.public_url:
        checks.append(await _check(settings.connector.public_url))
    if settings.web.enabled:
        checks.append(await _check(settings.web.origin))
    return checks


def check_ingress(settings, *, as_json=False):
    checks = asyncio.run(_checks(settings))
    success = bool(checks) and all(c["result"] in {"auth-required", "web-ready"} for c in checks)
    if as_json:
        print(json.dumps({"ok": success, "checks": checks}, ensure_ascii=True, indent=2))
    elif not checks:
        print_line("No enabled endpoint. Set connector.public_url or enable web.origin.")
    else:
        for report in checks:
            print_line(report["url"])
            print_line(
                f"  DNS {report['dns']}  ·  TLS {report['tls']}  ·  "
                f"HTTP {report.get('status', '—')}  ·  {report['elapsed_ms']} ms"
            )
            print_line("  " + _RESULTS[report["result"]])
    return int(not success)


def check_route(mesh, index: int, fingerprint: str | None):
    started = monotonic()
    status, result, hop = asyncio.run(measure_route(mesh, index, fingerprint, manual=True))
    elapsed = max(1, round((monotonic() - started) * 1000))
    print_line(f"Transport check · {elapsed} ms · no agent login")
    if hop is not None:
        print_line(f"Hop {hop} · {mesh.routes[index - 1][hop]}")
    print_line(f"Path {index}  ·  " + (f"HTTP {status}" if status else "No HTTP response"))
    print_line(_RESULTS[result])
    return int(result != "auth-required")
