"""Read the same v1 endpoints with a delegated file or a temporary owner grant."""

from __future__ import annotations

import re
import sys
from contextlib import contextmanager
from datetime import UTC, datetime

import httpx

from acp_gateway.cli.device_file import client_base_url, export_device, load_device
from acp_gateway.cli.inbox_args import CHANNELS
from acp_gateway.cli.inbox_view import InboxView

_ROUTES = "/api/v1"
_SESSIONS = "/client-sessions"
_FILTERS = ("channel", "computer", "agent", "status", "delivery", "attention", "before", "limit")


def _connect(url, token):
    return httpx.Client(
        base_url=url,
        headers={"Authorization": f"Bearer {token}"},
        trust_env=False,
        follow_redirects=False,
        timeout=10,
    )


class RequestError(ValueError):
    def __init__(self, status: int):
        self.status = status
        detail = {
            401: "session expired, revoked or invalid",
            403: "permission or channel not available",
            404: "not found or no longer visible",
            409: "task is still running",
            422: "invalid filters or device options",
            429: "too many requests or sessions",
            503: "gateway is starting",
        }.get(status, "client request failed")
        super().__init__(f"HTTP {status}: {detail}")


def _call(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    if not response.is_success:
        # Never pass server-supplied error text, secrets or terminal escapes through.
        raise RequestError(response.status_code)
    if response.status_code == 204:
        return None
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("invalid client response")
    return data


def _revoke(owner, device_id, *, cleanup=False):
    if not re.fullmatch(r"[a-f0-9]{24}", device_id):
        raise ValueError("invalid device ID")
    try:
        _call(owner, "DELETE", f"{_SESSIONS}/{device_id}")
    except RequestError as exc:
        if not (cleanup and exc.status == 404):
            raise


def _pair(owner, args, view, grant):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("pairing requires a private interactive terminal")
    base = _SESSIONS + "/pair"
    try:
        invite = _call(owner, "POST", base, json=grant)
    except RequestError as exc:
        if exc.status in {404, 405}:
            raise ValueError(
                "enable web.enabled and configure web.origin on the dispatcher"
            ) from None
        raise
    key = invite["id"]
    if not re.fullmatch(r"[a-f0-9]{24}", key):
        raise ValueError("invalid invitation ID")
    confirming = False
    try:
        code = view.pair(invite["url"], grant, link=args.link)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("pairing cancelled")
        confirming = True
        device = _call(owner, "POST", f"{base}/{key}/confirm", json={"code": code})
    except BaseException as exc:
        try:
            _call(owner, "DELETE", f"{base}/{key}")
        except (ValueError, httpx.HTTPError):
            if confirming and not isinstance(exc, RequestError):
                view.notice("pair_unknown")
        raise
    view.devices(device)


def _devices(owner, gateway, args, view):
    if args.device_action == "revoke":
        _revoke(owner, args.device_id)
        view.revoked(args.device_id)
        return
    if args.device_action == "list":
        view.devices(_call(owner, "GET", _SESSIONS))
        return
    grant = {
        "name": args.name,
        "channels": args.channel or ["cli"],
        "computer": args.computer,
        "permissions": [k for k in ("results", "nodes") if getattr(args, k)],
        "ttl_minutes": args.ttl_minutes,
    }
    if args.device_action == "pair":
        grant["channels"] = args.channel or ["web"]
        if args.control and ("web" not in grant["channels"] or not args.computer):
            raise ValueError("--control requires --computer and the web channel")
        if args.approve and not (args.control and args.results):
            raise ValueError("--approve requires --control and --results")
        if args.handoff and not args.approve:
            raise ValueError("--handoff requires --approve")
        grant["permissions"].extend(
            k for k in ("control", "approve", "handoff") if getattr(args, k)
        )
        return _pair(owner, args, view, grant)
    issued = _call(owner, "POST", _SESSIONS, json=grant)
    device = issued["device"]
    try:
        export_device(args.out, gateway.host, gateway.port, issued["token"])
    except BaseException:
        _revoke(owner, device["id"], cleanup=True)
        raise
    view.devices(device)


@contextmanager
def _temporary_reader(owner, url, args):
    permissions = []
    if (args.job_id and not args.timeline and not args.explain) or args.interactive:
        permissions.append("results")
    if args.nodes or args.interactive or args.timeline:
        permissions.append("nodes")
    grant = {
        "name": "acpgw inbox",
        "channels": [args.channel] if args.channel else list(CHANNELS),
        "computer": args.computer,
        "permissions": permissions,
        "ttl_minutes": 15 if args.interactive or args.watch else 1,
    }
    issued = _call(owner, "POST", _SESSIONS, json=grant)
    try:
        with _connect(url, issued["token"]) as client:
            yield client
    finally:
        try:
            _revoke(owner, issued["device"]["id"], cleanup=True)
        except (ValueError, httpx.HTTPError):
            if not args.explain:
                raise
            raise ValueError(
                "could not confirm closing the temporary inbox session. Check acpgw devices list."
            ) from None


def _validate(args):
    if args.explain and (args.timeline or args.watch or args.interactive):
        raise ValueError("--explain needs a single snapshot without --timeline, --watch or -i")
    if args.timeline and not args.job_id:
        raise ValueError("--timeline requires a job ID")
    if args.watch and (args.interactive or args.nodes or args.job_id or args.before is not None):
        raise ValueError("watch follows the first page of the task list only")
    if args.job_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.job_id):
        raise ValueError("invalid task ID")
    if (args.nodes or args.job_id) and (
        (args.nodes and args.job_id)
        or args.interactive
        or any(getattr(args, key) is not None for key in _FILTERS)
    ):
        raise ValueError("filters and interactive mode are for the task list only")
    if args.limit is not None and not 1 <= args.limit <= 50:
        raise ValueError("page size must be 1..50")
    if args.interactive and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("interactive inbox requires a terminal")


def _detail(client, job_id, view, *, timeline):
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        raise ValueError("invalid task ID")
    resource = "timeline" if timeline else "result"
    data = _call(client, "GET", f"{_ROUTES}/tasks/{job_id}/{resource}")
    if timeline:
        view.timeline(data)
    else:
        view.result(data)


def _watch(client, options, view):
    """SSE hints are invalidations, never commands, task data or destination URLs."""
    previous = None
    with client.stream("GET", _ROUTES + "/events", timeout=25) as response:
        if not response.is_success:
            raise RequestError(response.status_code)
        if response.headers.get("content-type", "").split(";")[0] != "text/event-stream":
            raise ValueError("expected a task event stream")
        refresh = False
        for line in response.iter_lines():
            if line.startswith("event:"):
                refresh = line[6:].strip() == "refresh"
            elif not line and refresh:
                refresh = False
                page = _call(client, "GET", _ROUTES + "/tasks", params=options)
                if page != previous:
                    view.snapshot(page)
                    previous = page
    raise ValueError("task stream ended or session expired, reopen the inbox")


def _explain(client, args, view, filters):
    from acp_gateway import diagnostics

    if args.job_id:
        row = _call(client, "GET", f"{_ROUTES}/tasks/{args.job_id}")
        if row.get("id") != args.job_id:
            raise ValueError("unexpected task metadata")
        view.explain([diagnostics.task(row, datetime.now(UTC))])
        return
    resource = "nodes" if args.nodes else "tasks"
    data = _call(client, "GET", f"{_ROUTES}/{resource}", params=filters)
    rows = data.get(resource)
    if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
        raise ValueError("invalid diagnostic snapshot")
    project = diagnostics.node if args.nodes else diagnostics.task
    now = datetime.now(UTC)
    view.explain(
        [project(item, now) for item in rows], None if args.nodes else data.get("next_before")
    )


def _inbox(client, args, view):
    options = {k: getattr(args, k) for k in _FILTERS if getattr(args, k) is not None}
    if args.explain:
        return _explain(client, args, view, options)
    if args.nodes:
        view.nodes(_call(client, "GET", _ROUTES + "/nodes"))
        return
    if args.job_id:
        _detail(client, args.job_id, view, timeline=args.timeline)
        return
    if args.watch:
        return _watch(client, options, view)
    if not args.interactive:
        view.page(_call(client, "GET", _ROUTES + "/tasks", params=options))
        return

    options.setdefault("limit", 10)
    pages = [options.pop("before", None)]
    while True:
        params = dict(options)
        if pages[-1] is not None:
            params["before"] = pages[-1]
        try:
            page = _call(client, "GET", _ROUTES + "/tasks", params=params)
        except RequestError as exc:
            if exc.status != 404 or pages[-1] is None:
                raise
            view.notice("expired")
            pages[:] = [None]
            continue
        view.filter_bar(options)
        view.page(page, number=len(pages))
        while True:
            key = view.action(
                count=len(page["tasks"]),
                next_page=bool(page["next_before"]),
                previous=len(pages) > 1,
            )
            if key == "q":
                return
            if key == "n" and page["next_before"]:
                pages.append(page["next_before"])
                break
            if key == "p" and len(pages) > 1:
                pages.pop()
                break
            if key in {"v", "i", "m"}:
                device = _call(client, "GET", _ROUTES + "/me")
                if key in {"i", "m"}:
                    if key == "m":
                        if "nodes" not in device["permissions"]:
                            view.notice("no_nodes")
                            continue
                        view.nodes(_call(client, "GET", _ROUTES + "/nodes"))
                    else:
                        view.devices(device)
                    view.back()
                    view.filter_bar(options)
                    view.page(page, number=len(pages))
                    continue
                if "results" not in device["permissions"]:
                    view.notice("denied")
                    continue
                options["preview"] = not options.get("preview")
            if key == "a":
                options["attention"] = not options.get("attention")
            if key == "w":
                if options.get("status") == "running":
                    options.pop("status")
                    if args.status and args.status != "running":
                        options["status"] = args.status
                else:
                    options["status"] = "running"
            if key in {"r", "v", "a", "w"}:
                pages[:] = [None]
                break
            selection = re.fullmatch(r"(t\s*)?([1-9][0-9]?)", key)
            if not selection or int(selection[2]) > len(page["tasks"]):
                view.notice("invalid")
                continue
            row = page["tasks"][int(selection[2]) - 1]
            try:
                _detail(client, row["id"], view, timeline=bool(selection[1]))
            except RequestError as exc:
                reason = {403: "denied", 404: "missing", 409: "running"}.get(exc.status)
                if reason is None:
                    raise
                view.notice(reason)
            view.back()
            view.page(page, number=len(pages))


def run(config, args) -> int:
    view = InboxView(getattr(args, "lang", None), getattr(args, "json", False))
    if args.command == "inbox":
        _validate(args)
        if args.device_file is not None:
            with _connect(*load_device(args.device_file)) as client:
                _inbox(client, args, view)
            return 0

    from acp_gateway.daemon import owner_token

    gateway = config.settings.gateway
    url = client_base_url(gateway.host, gateway.port)
    with _connect(url, owner_token(config).get_secret_value()) as owner:
        if args.command == "devices":
            _devices(owner, gateway, args, view)
        else:
            with _temporary_reader(owner, url, args) as client:
                _inbox(client, args, view)
    return 0
